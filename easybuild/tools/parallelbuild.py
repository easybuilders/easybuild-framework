# #
# Copyright 2012-2026 Ghent University
#
# This file is part of EasyBuild,
# originally created by the HPC team of Ghent University (http://ugent.be/hpc/en),
# with support of Ghent University (http://ugent.be/hpc),
# the Flemish Supercomputer Centre (VSC) (https://www.vscentrum.be),
# Flemish Research Foundation (FWO) (http://www.fwo.be/en)
# and the Department of Economy, Science and Innovation (EWI) (http://www.ewi-vlaanderen.be/en).
#
# https://github.com/easybuilders/easybuild
#
# EasyBuild is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation v2.
#
# EasyBuild is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with EasyBuild.  If not, see <http://www.gnu.org/licenses/>.
# #
"""
Module for doing parallel builds. This uses a PBS-like cluster. You should be able to submit jobs (which can have
dependencies)

Support for PBS is provided via the PbsJob class. If you want you could create other job classes and use them here.

Authors:

* Toon Willems (Ghent University)
* Kenneth Hoste (Ghent University)
* Stijn De Weirdt (Ghent University)
* Bart Oldeman (McGill University, Calcul Quebec, Digital Research Alliance of Canada)
"""
import math
import os
import re

from easybuild.base import fancylogger
from easybuild.framework.easyblock import get_easyblock_instance
from easybuild.framework.easyconfig.easyconfig import ActiveMNS
from easybuild.tools.build_log import EasyBuildError
from easybuild.tools.bwrap import get_bwrap_info
from easybuild.tools.config import build_option, get_repository, get_repositorypath, install_path
from easybuild.tools.filetools import get_cwd
from easybuild.tools.module_naming_scheme.utilities import det_full_ec_version
from easybuild.tools.job.backend import job_backend, JobBackend
from easybuild.tools.repository.repository import init_repository


_log = fancylogger.getLogger('parallelbuild', fname=False)


def _to_key(dep):
    """Determine key for specified dependency."""
    return ActiveMNS().det_full_module_name(dep)


class BulkJobSubmission:
    """
    Bulk job submission (from init() to complete() of the job backend), which can be used by multiple calls to
    build_easyconfigs_in_parallel (e.g. one for each entry of an easystack file), so each module gets only one job,
    and jobs can depend on jobs submitted in earlier calls.
    """

    def __init__(self, testing=False):
        """
        Constructor.

        :param testing: if True, use dummy job backend instead of the configured one
        """
        self.testing = testing
        self.backend = None
        # keep track of which job builds which module, by (module install path, module name)
        self._module_to_job = {}

    def _key(self, mod_name):
        """Return key in _module_to_job for specified module (in current module install path)."""
        # module install path (as added to $MODULEPATH), since a module with the same name in another module install
        # path is another installation, which may not be found by jobs for this module install path
        mod_install_path = os.path.join(install_path(typ='modules'), build_option('suffix_modules_path'))
        return (mod_install_path, mod_name)

    def get_job(self, mod_name):
        """Return job for specified module (in current module install path), or None if there is none."""
        return self._module_to_job.get(self._key(mod_name))

    def add_job(self, job):
        """Register submitted job for the module it builds (in current module install path)."""
        self._module_to_job[self._key(job.module)] = job

    def has_jobs(self):
        """Return whether any jobs were submitted."""
        return bool(self._module_to_job)

    def init(self):
        """Initialise job backend, if that wasn't done yet."""
        if self.backend is None:
            backend = JobBackend() if self.testing else job_backend()
            if backend is None:
                raise EasyBuildError("Can not use --job if no job backend is available.")

            try:
                backend.init()
            except RuntimeError as err:
                raise EasyBuildError("connection to server failed (%s: %s), can't submit jobs.",
                                     err.__class__.__name__, err)
            self.backend = backend

    def complete(self):
        """Complete bulk job submission (if job backend was initialised, and jobs were submitted)."""
        if self.backend is not None and self.has_jobs():
            self.backend.complete()


def build_easyconfigs_in_parallel(build_command, easyconfigs, output_dir='easybuild-build', testing=False,
                                  prepare_first=True, tweak_map=None, try_opts='', shared_bulk_submission=None):
    """
    Build easyconfigs in parallel by submitting jobs to a batch-queuing system.
    Return list of jobs submitted.

    Argument `easyconfigs` is a list of easyconfigs which can be
    built: e.g. they have no unresolved dependencies.  This function
    will build them in parallel by submitting jobs.

    :param build_command: build command to use
    :param easyconfigs: list of easyconfig files
    :param output_dir: output directory
    :param testing: If `True`, skip actual job submission
    :param prepare_first: prepare by runnning fetch step first for each easyconfig
    :param tweak_map: Mapping from tweaked to original easyconfigs
    :param try_opts: --try-* options to pass if the easyconfig is tweaked
    :param shared_bulk_submission: BulkJobSubmission instance that is shared with other calls, and completed by
                                   the caller; no job is submitted for modules that already have a job in it
    """
    _log.info("going to build these easyconfigs in parallel: %s", [os.path.basename(ec['spec']) for ec in easyconfigs])

    bulk_submission = shared_bulk_submission or BulkJobSubmission(testing=testing)
    bulk_submission.init()
    active_job_backend = bulk_submission.backend

    # dependencies have already been resolved,
    # so one can linearly walk over the list and use previous job id's
    jobs = []

    for easyconfig in easyconfigs:
        if bulk_submission.get_job(easyconfig['ec'].full_mod_name) is not None:
            _log.info("Not submitting job for %s, since a job for it was already submitted",
                      easyconfig['ec'].full_mod_name)
            continue

        # this is very important, otherwise we might have race conditions
        # e.g. GCC-4.5.3 finds cloog.tar.gz but it was incorrectly downloaded by GCC-4.6.3
        # running this step here, prevents this
        if prepare_first and not testing:
            prepare_easyconfig(easyconfig)

        # convert <tweaked easyconfig.eb> to <original-easyconfig.eb --try-xxx> to avoid needing a shared tmpdir
        spec = easyconfig['spec']
        if spec in (tweak_map or {}):
            spec = tweak_map[spec] + try_opts

        # the new job will only depend on already submitted jobs
        _log.info("creating job for ec: %s using %s" % (os.path.basename(easyconfig['spec']), spec))
        new_job = create_job(active_job_backend, build_command, easyconfig, output_dir=output_dir, spec=spec)

        # filter out dependencies marked as external modules
        deps = [d for d in easyconfig['ec'].all_dependencies if not d.get('external_module', False)]

        dep_mod_names = map(ActiveMNS().det_full_module_name, deps)
        job_deps = [job for job in map(bulk_submission.get_job, dep_mod_names) if job is not None]

        # actually (try to) submit job
        active_job_backend.queue(new_job, job_deps)
        _log.info("job %s for module %s has been submitted", new_job, new_job.module)

        bulk_submission.add_job(new_job)
        jobs.append(new_job)

    # a shared bulk job submission is completed by the caller
    if shared_bulk_submission is None:
        bulk_submission.complete()

    return build_command if testing else jobs


def submit_jobs(ordered_ecs, cmd_line_opts, testing=False, prepare_first=True, tweak_map=None,
                shared_bulk_submission=None):
    """
    Submit jobs.
    :param ordered_ecs: list of easyconfigs, in the order they should be processed
    :param cmd_line_opts: list of command line options (in 'longopt=value' form)
    :param testing: If `True`, skip actual job submission
    :param prepare_first: prepare by runnning fetch step first for each easyconfig
    :param tweak_map: Mapping from tweaked to original easyconfigs
    :param shared_bulk_submission: BulkJobSubmission instance that is shared with other calls, and completed by
                                   the caller
    """
    curdir = get_cwd()

    # regex patterns for options to ignore and tweak options (help options can't reach here)
    ignore_opts = re.compile('^--robot$|^--job|^--try-.*$|^--easystack$')
    try_opts_re = re.compile('^--try-.*$')

    # generate_cmd_line returns the options in form --longopt=value
    opts = [o for o in cmd_line_opts if not ignore_opts.match(o.split('=')[0])]
    try_opts = [o for o in cmd_line_opts if try_opts_re.match(o.split('=')[0])]

    # add --disable-job to make sure the submitted job doesn't submit a job itself,
    # resulting in an infinite cycle of jobs;
    # this can happen if job submission is enabled via a configuration file or via $EASYBUILD_JOB,
    # cfr. https://github.com/easybuilders/easybuild-framework/issues/3307
    opts.append('--disable-job')

    bwrap_cmd = get_bwrap_info('bwrap_cmd')
    if bwrap_cmd:
        opts.extend(get_bwrap_info('bwrap_eb_options'))

    # compose string with command line options, properly quoted and with '%' characters escaped
    opts_str = ' '.join(opts).replace('%', '%%')
    try_opts_str = ' ' + ' '.join(try_opts).replace('%', '%%')

    pre_cmd = [
        "unset TMPDIR",
        f"cd {curdir}",
    ]

    eb_cmd = build_option('job_eb_cmd')
    full_eb_cmd = f"{eb_cmd} %(spec)s {opts_str} %(add_opts)s --testoutput=%(output_dir)s"

    if bwrap_cmd:
        full_eb_cmd = ' '.join(bwrap_cmd) + ' ' + full_eb_cmd

    command = ' && '.join(pre_cmd + [full_eb_cmd])

    _log.info("Command template for jobs: %s", command)
    if testing:
        _log.debug("Skipping actual submission of jobs since testing mode is enabled")
    return build_easyconfigs_in_parallel(command, ordered_ecs, testing=testing, prepare_first=prepare_first,
                                         tweak_map=tweak_map, try_opts=try_opts_str,
                                         shared_bulk_submission=shared_bulk_submission)


def create_job(job_backend, build_command, easyconfig, output_dir='easybuild-build', spec=''):
    """
    Creates a job to build a *single* easyconfig.

    :param job_backend: A factory object for querying server parameters and creating actual job objects
    :param build_command: format string for command, full path to an easyconfig file will be substituted in it
    :param easyconfig: easyconfig as processed by process_easyconfig
    :param output_dir: optional output path; --regtest-output-dir will be used inside the job with this variable
    :param spec: untweaked easyconfig name with optional --try-* options

    returns the job
    """
    # obtain unique name based on name/easyconfig version tuple
    ec_tuple = (easyconfig['ec']['name'], det_full_ec_version(easyconfig['ec']))
    name = '-'.join(ec_tuple)

    # determine whether additional options need to be passed to the 'eb' command
    add_opts = ''
    if easyconfig['hidden']:
        add_opts += ' --hidden'

    # create command based on build_command template
    command = build_command % {
        'add_opts': add_opts,
        'output_dir': os.path.join(os.path.abspath(output_dir), name),
        'spec': spec or easyconfig['spec'],
    }

    # just use latest build stats
    repo = init_repository(get_repository(), get_repositorypath())
    buildstats = repo.get_buildstats(*ec_tuple)
    extra = {}
    if buildstats:
        previous_time = buildstats[-1]['build_time']
        extra['hours'] = int(math.ceil(previous_time * 2 / 60))

    if build_option('job_cores'):
        extra['cores'] = build_option('job_cores')

    job = job_backend.make_job(command, name, **extra)
    job.module = easyconfig['ec'].full_mod_name

    return job


def prepare_easyconfig(ec):
    """
    Prepare for building specified easyconfig (fetch sources)
    :param ec: parsed easyconfig (EasyConfig instance)
    """
    try:
        easyblock_instance = get_easyblock_instance(ec)
        easyblock_instance.update_config_template_run_step()
        easyblock_instance.fetch_step(skip_checksums=True)
        _log.debug("Cleaning up log file %s..." % easyblock_instance.logfile)
        easyblock_instance.close_log()
        os.remove(easyblock_instance.logfile)
    except (OSError, EasyBuildError) as err:
        raise EasyBuildError("An error occurred while preparing %s: %s", ec, err)
