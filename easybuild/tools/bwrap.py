#!/usr/bin/env python
# #
# Copyright 2009-2026 Ghent University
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
Module for handling installations with bwrap (bubblewrap)

Authors:

* Samuel Moors (Vrije Universiteit Brussel)
"""
import functools
import json
import os
import shlex
import stat
import subprocess
import sys
import time

from easybuild.base import fancylogger
from easybuild.framework.easyconfig.easyconfig import ActiveMNS
from easybuild.tools.build_log import EasyBuildError, dry_run_msg, print_msg, print_warning
from easybuild.tools.config import BWRAP_DEPLOY_RSYNC, BWRAP_DEPLOY_SWAP, IGNORE
from easybuild.tools.config import build_option, install_path, ConfigurationVariables
from easybuild.tools.filetools import adjust_permissions, check_lock, copy_dir, copy_file, create_lock, mkdir
from easybuild.tools.filetools import read_file, remove_dir, remove_file, remove_lock, rename_path, symlink, which
from easybuild.tools.filetools import write_file
from easybuild.tools.module_generator import module_generator_class
from easybuild.tools.run import RunShellCmdError, run_shell_cmd
from easybuild.tools.utilities import trace_msg


BWRAP_INFO_JSON = 'bwrap_info.json'

# module to run with 'python -m' to rerun EasyBuild
EASYBUILD_MAIN = 'easybuild.main'

# subdirectory of bwrap install path with markers for successful installations (one file per installation subdir)
BWRAP_SUCCESS_DIR = 'success'
BWRAP_WORKDIR = 'workdir'

# suffixes for (hidden) paths next to the final location, used while deploying bwrap installations
BWRAP_DEPLOY_NEW_SUFFIX = '.eb-bwrap-new'
BWRAP_DEPLOY_OLD_SUFFIX = '.eb-bwrap-old'

# structure of bwrap info (written to bwrap_info.json): type of value for each key
BWRAP_INFO_STRUCTURE = {
    'bwrap_cmd': list,
    'bwrap_eb_options': list,
    'bwrap_installpath': str,
    'bwrap_installpath_software': str,
    'bwrap_installpath_modules': str,
    'installpath_modules': str,
    'installpath_software': str,
    # installations with their module files, in dependency order
    'installations': list,
}
# structure of each installation in bwrap info (see det_installations)
BWRAP_INFO_INSTALLATION_STRUCTURE = {'install_subdir': str, 'module_file': str, 'module_symlinks': list}

# global state to exchange info required when using bwrap between EasyBuild sessions
_bwrap_info = {key: typ() for key, typ in BWRAP_INFO_STRUCTURE.items()}

# configuration settings that are relevant for bwrap, used to check that they are the same for all easystack entries
_bwrap_config = {}

_log = fancylogger.getLogger('bwrap', fname=False)


def get_bwrap_info(key):
    """
    Get specified info w.r.t. use of bwrap

    :param key: key of info to get (see _bwrap_info)
    :return: value for specified key
    """
    if key in _bwrap_info:
        return _bwrap_info[key]
    else:
        raise EasyBuildError(f"Unknown key specified to get bwrap info: {key}")


def set_bwrap_info(key, value):
    """
    Set specified info w.r.t. use of bwrap

    :param key: key of info to set (see _bwrap_info)
    :param value: value to set
    """
    if key in _bwrap_info:
        _bwrap_info[key] = value
    else:
        raise EasyBuildError(f"Unknown key specified to set bwrap info: {key}")


def update_bwrap_info(key, value):
    """
    Update specified info w.r.t. use of bwrap (only supports 'list' values currently):
    only items that are not in the list yet are added (at the end, so the order is retained)

    :param key: key of info to update (see _bwrap_info)
    :param value: list of items to add
    """
    if key in _bwrap_info:
        current_value = _bwrap_info[key]
        if isinstance(current_value, list) and isinstance(value, list):
            current_value.extend(x for x in value if x not in current_value)
        else:
            raise EasyBuildError("Unknown type of value encountered when updating bwrap info!")
    else:
        raise EasyBuildError(f"Unknown key specified to update bwrap info: {key}")


def check_bwrap_config(bwrap_installpath):
    """
    Check that configuration settings that are relevant for bwrap are the same for all easyconfigs to be installed:
    each entry in an easystack file can have its own options, but the bwrap command is only prepared once

    :param bwrap_installpath: bwrap install path
    """
    # with --module-only, the installation directory is not (re)installed, while the existing installation is hidden
    # in the bwrap namespace: the module file would be generated for an empty installation, which would be deployed
    if build_option('module_only'):
        raise EasyBuildError("--module-only is not supported with --bwrap, "
                             "use it without --bwrap and with a separate --installpath-modules")

    config = {
        'bwrap-installpath': bwrap_installpath,
        'bwrap-options': build_option('bwrap_options'),
        'installpath-modules': os.path.realpath(install_path(typ='modules')),
        'installpath-software': os.path.realpath(install_path(typ='software')),
    }
    if _bwrap_config:
        diffs = [f"* {key}: {_bwrap_config[key]} vs {value}" for key, value in sorted(config.items())
                 if value != _bwrap_config[key]]
        if diffs:
            raise EasyBuildError("Configuration settings that are relevant for --bwrap must be the same "
                                 "for all easystack entries:\n%s", '\n'.join(diffs))
    else:
        _bwrap_config.update(config)
        # bwrap install path may be set per easystack entry, so it can differ from the one on the command line
        set_bwrap_info('bwrap_installpath', bwrap_installpath)


def det_installations(specs):
    """
    Determine installations for easyconfigs to be installed in bwrap namespace, with their module files,
    in the order of the specified easyconfig specs (dependencies first)

    :param specs: list of easyconfig specs (dicts) to be installed, in dependency order
    :return: list of dicts with installation subdirectory ('install_subdir', relative to the software install path),
             module file path ('module_file') and paths of symlinks to module file ('module_symlinks', e.g. in
             moduleclass subdirectory), relative to the modules install path
    """
    mns = ActiveMNS()
    mod_gen_class = module_generator_class()
    installations = []
    data_ecs = []
    for spec in specs:
        # skip dummy entries for dependencies without an easyconfig
        if spec['ec'] is None:
            continue
        # data is installed in a separate install path (or a custom one with Dataset's 'data_install_path')
        if spec['ec']['data_sources']:
            data_ecs.append(spec['spec'])
            continue
        installations.append({
            'install_subdir': mns.det_install_subdir(spec['ec']),
            'module_file': mod_gen_class.get_module_relpath(spec['full_mod_name']),
            'module_symlinks': [mod_gen_class.get_module_relpath(spec['full_mod_name'], mod_path_suffix=subdir)
                                for subdir in mns.det_module_symlink_paths(spec['ec'])],
        })

    # all unsupported easyconfigs are listed in the error
    if data_ecs:
        raise EasyBuildError("Installing easyconfigs with 'data_sources' is not supported (yet) with --bwrap:\n%s",
                             '\n'.join('* ' + ec for ec in data_ecs))

    return installations


def check_bwrap_info_structure(bwrap_info, descr):
    """
    Check structure of bwrap info (see BWRAP_INFO_STRUCTURE and BWRAP_INFO_INSTALLATION_STRUCTURE)

    :param bwrap_info: bwrap info to check
    :param descr: description of bwrap info, used in error message
    """
    if not isinstance(bwrap_info, dict):
        raise EasyBuildError(f"Unexpected structure of {descr}: should be a dict")

    # bwrap info itself and each installation in it, with their expected structure
    to_check = [('', bwrap_info, BWRAP_INFO_STRUCTURE)]
    if isinstance(bwrap_info.get('installations'), list):
        to_check.extend((f"installations[{idx}]: ", inst, BWRAP_INFO_INSTALLATION_STRUCTURE)
                        for idx, inst in enumerate(bwrap_info['installations']))

    problems = []
    for prefix, values, structure in to_check:
        if not isinstance(values, dict):
            problems.append(f"{prefix}should be a dict")
            continue
        for key, typ in structure.items():
            if key not in values:
                problems.append(f"{prefix}missing '{key}'")
            elif not isinstance(values[key], typ):
                problems.append(f"{prefix}'{key}' should be a {typ.__name__}")

    if problems:
        raise EasyBuildError(f"Unexpected structure of {descr}:\n" + '\n'.join(f"* {x}" for x in problems))


def det_success_marker(bwrap_installpath, install_subdir):
    """
    Determine path to marker for successful installation in bwrap namespace

    :param bwrap_installpath: bwrap install path
    :param install_subdir: installation subdirectory, relative to the software install path
    :return: path to marker file
    """
    return os.path.join(bwrap_installpath, BWRAP_SUCCESS_DIR, install_subdir)


def mark_bwrap_success(ec):
    """
    Mark installation for specified easyconfig as successful, if it was done in a bwrap namespace
    (so it can be deployed with --bwrap-deploy)

    :param ec: easyconfig spec (dict) that was installed successfully
    """
    # only in bwrap namespace ($EB_BWRAP_CMD is set by bwrap command, see prepare_bwrap)
    if not os.getenv('EB_BWRAP_CMD'):
        return
    marker = det_success_marker(build_option('bwrap_installpath'), ActiveMNS().det_install_subdir(ec['ec']))
    write_file(marker, '')
    _log.info(f"Installation marked as successful in bwrap namespace: {marker}")


def lock_bwrap_installpath(func):
    """
    Decorator to lock bwrap install path (first argument) while running function, so --bwrap and --bwrap-deploy
    do not change bwrap_info.json and success markers in the same bwrap install path at the same time
    """
    @functools.wraps(func)
    def wrapper(bwrap_installpath, *args, **kwargs):
        if build_option('ignore_locks') or build_option('dry_run') or build_option('extended_dry_run'):
            return func(bwrap_installpath, *args, **kwargs)

        # lock is in bwrap install path itself, since locks directory can be different for --bwrap and --bwrap-deploy
        # (absolute lock name, so locks directory is not used)
        lock_name = os.path.join(os.path.realpath(bwrap_installpath), '.locks', 'bwrap_installpath')
        check_lock(lock_name)
        create_lock(lock_name)
        try:
            return func(bwrap_installpath, *args, **kwargs)
        finally:
            remove_lock(lock_name)

    return wrapper


@lock_bwrap_installpath
def prepare_bwrap(bwrap_installpath, job=False):
    """
    Prepare for running EasyBuild with bwrap:
    - update _bwrap_info
    - write json metadata file with contents of _bwrap_info
    - compose bwrap command, which sets environment variable $EB_BWRAP_CMD in bwrap namespace

    :param bwrap_installpath: bwrap install path
    :param job: whether installations are done in jobs (--job)
    """
    # installations of earlier run must be deployed (or discarded) first, so they never get lost
    # (also not when that run is still running, e.g. in jobs)
    bwrap_infopath = os.path.join(bwrap_installpath, BWRAP_INFO_JSON)
    if os.path.exists(bwrap_infopath):
        raise EasyBuildError(f"Installations of an earlier --bwrap run in {bwrap_installpath} are not deployed yet "
                             "(and may still be in progress): deploy them with --bwrap-deploy, "
                             "or use another bwrap install path (--bwrap-installpath). "
                             "To discard them instead, make sure that run has finished (including its jobs), "
                             f"then remove {bwrap_infopath}")

    set_bwrap_info('bwrap_installpath', bwrap_installpath)

    installpath_software = os.path.realpath(install_path(typ='software'))
    set_bwrap_info('installpath_software', installpath_software)

    installpath_modules = os.path.realpath(install_path(typ='modules'))
    set_bwrap_info('installpath_modules', installpath_modules)

    # make sure install paths exist, so mount targets never go above them
    for descr, path in [('software', installpath_software), ('modules', installpath_modules)]:
        try:
            mkdir(path, parents=True)
        except EasyBuildError as err:
            raise EasyBuildError(f"{descr} install path {path} does not exist and could not be created: {err}") from err

    variables = ConfigurationVariables()
    bwrap_installpath_software = os.path.join(bwrap_installpath, variables['subdir_software'])
    bwrap_installpath_modules = os.path.join(bwrap_installpath, variables['subdir_modules'])
    set_bwrap_info('bwrap_installpath_software', bwrap_installpath_software)
    set_bwrap_info('bwrap_installpath_modules', bwrap_installpath_modules)

    bwrap_cmd = ['bwrap', '--dev-bind', '/', '/']

    # store bwrap options in a set to avoid duplicate binds
    bwrap_opts = set()

    mkdir(bwrap_installpath_modules, parents=True)

    if os.access(installpath_modules, os.W_OK):
        # copy installpath_modules to bwrap_installpath_modules to ensure all installed modules are available
        # required for building multiple unrelated easyconfigs (e.g. easystacks)
        copy_dir(installpath_modules, bwrap_installpath_modules, dirs_exist_ok=True)
        # bind mount the modules installpath
        bwrap_opts.add((
            '--bind', bwrap_installpath_modules, installpath_modules))
    else:
        # if the modules installpath is read-only, use overlayfs
        bwrap_workdir = os.path.join(bwrap_installpath, BWRAP_WORKDIR, 'modules')
        mkdir(bwrap_workdir, parents=True)
        # pre-create the module directories in the upper layer, since directories that only exist
        # in the read-only lower layer are not writable in the overlay (except for the overlay root)
        for inst in get_bwrap_info('installations'):
            for mod_relpath in [inst['module_file']] + inst['module_symlinks']:
                mkdir(os.path.dirname(os.path.join(bwrap_installpath_modules, mod_relpath)), parents=True)
        bwrap_opts.add((
            '--overlay-src', installpath_modules,
            '--overlay', bwrap_installpath_modules, bwrap_workdir, installpath_modules))

    # add user-specified extra options to the bwrap command
    bwrap_options = build_option('bwrap_options')
    if bwrap_options:
        bwrap_cmd.extend(bwrap_options)

    # installations are only marked as successful again once they are (re)installed successfully
    for inst in get_bwrap_info('installations'):
        marker = det_success_marker(bwrap_installpath, inst['install_subdir'])
        if os.path.exists(marker):
            remove_file(marker)

    # bind mount (or overlay) all software directories
    for subdir in sorted(inst['install_subdir'] for inst in get_bwrap_info('installations')):
        installdir = os.path.join(installpath_software, subdir)
        bwrap_installdir = os.path.join(bwrap_installpath_software, subdir)
        mkdir(bwrap_installdir, parents=True)

        use_overlayfs = False
        try:
            mkdir(installdir, parents=True)
        except EasyBuildError:
            # if we can't create the external installation directory, try to use overlayfs
            use_overlayfs = True

        if use_overlayfs:
            # the installation directory does not exist (mkdir does not fail for an existing directory, read-only
            # or not, which is used as mount target for a bind mount), so it only exists in the upper layer:
            # deleting files in it never creates whiteouts, and recreating it never marks it as opaque
            # (both only needed to hide files in the lower layer), so it can be deployed by just copying it
            # go up the tree until we find a directory that exists
            while not os.path.exists(installdir):
                installdir = os.path.dirname(installdir)
                bwrap_installdir = os.path.dirname(bwrap_installdir)
            # use a separate workdir per overlay target, so each target is only overlaid once
            rel_target = os.path.relpath(installdir, installpath_software)
            bwrap_workdir = os.path.normpath(os.path.join(bwrap_installpath, BWRAP_WORKDIR, 'software', rel_target))
            mkdir(bwrap_workdir, parents=True)
            # bwrap can not mount on a symlink, so mount on where it points to (same for bind mounts below)
            mount_target = os.path.realpath(installdir)
            bwrap_opts.add((
                '--overlay-src', mount_target,
                '--overlay', bwrap_installdir, bwrap_workdir, mount_target))
        else:
            bwrap_opts.add((
                '--bind', bwrap_installdir, os.path.realpath(installdir)))

    # checked before writing bwrap_info.json, so --bwrap can be run again right away (without --job)
    if job and any('--overlay' in opts for opts in bwrap_opts):
        raise EasyBuildError("--job is not supported with --bwrap for read-only install paths (which require "
                             "overlays): the bwrap install path must be on a local disk for overlays, and jobs "
                             "running at the same time would all use the same directory as overlay upper layer. "
                             "Run 'eb --bwrap' without --job in a single job instead.")

    # sort on mount target (last element), so parent directories are mounted before their subdirectories,
    # since mounting a parent directory afterwards would hide the subdirectory mount
    for x in sorted(bwrap_opts, key=lambda opts: (opts[-1], opts)):
        bwrap_cmd.extend(x)

    # $EB_BWRAP_CMD is only set in bwrap namespace (see mark_bwrap_success), to the bwrap command (without setting
    # $EB_BWRAP_CMD), so the interactive debug shell can be started in bwrap namespace (see run.py)
    bwrap_cmd.extend(['--setenv', 'EB_BWRAP_CMD', ' '.join(shlex.quote(x) for x in bwrap_cmd)])
    set_bwrap_info('bwrap_cmd', bwrap_cmd)
    bwrap_cmd_str = ' '.join(shlex.quote(x) for x in bwrap_cmd)

    # disable `--bwrap` to prepare for a real installation (in bwrap namespace),
    # and `--bwrap-deploy`, since deploying is done outside of the bwrap namespace (see deploy_after_bwrap)
    bwrap_eb_options = ['--disable-bwrap', '--disable-bwrap-deploy']
    set_bwrap_info('bwrap_eb_options', bwrap_eb_options)

    _log.info(f'Info needed for bwrap: {_bwrap_info}')

    # write json file with bwrap install info into bwrap installpath
    # same check as when reading it, so what is written can always be read
    check_bwrap_info_structure(_bwrap_info, 'bwrap info')
    write_file(bwrap_infopath, json.dumps(_bwrap_info, indent=2, sort_keys=True))

    print_msg('Building/installing in bwrap namespace')
    trace_msg(f'bwrap command (to prefix eb command): {bwrap_cmd_str}')
    trace_msg(f'bwrap info file: {bwrap_infopath}')
    trace_msg(f'bwrap EasyBuild options: {bwrap_eb_options}')


def read_bwrap_info_file(bwrap_installpath):
    """
    Read bwrap_info.json file in specified bwrap install path

    :param bwrap_installpath: bwrap install path
    :return: dict with contents of bwrap_info.json file
    """
    bwrap_infopath = os.path.join(bwrap_installpath, BWRAP_INFO_JSON)
    try:
        with open(bwrap_infopath) as fh:
            bwrap_info = json.load(fh)
    except FileNotFoundError as err:
        raise EasyBuildError(f"No {BWRAP_INFO_JSON} found in {bwrap_installpath}, "
                             "make sure EasyBuild was run with --bwrap and this bwrap install path") from err
    except (OSError, ValueError) as err:
        raise EasyBuildError(f"Failed to read {bwrap_infopath}: {err}") from err

    check_bwrap_info_structure(bwrap_info, bwrap_infopath)

    return bwrap_info


def is_safe_relpath(path):
    """
    Check whether specified path is a relative path below the directory it is relative to, without '..'

    :param path: path to check
    :return: True if path is safe, False otherwise
    """
    if not isinstance(path, str) or not path or os.path.isabs(path):
        return False
    return '..' not in path.split(os.sep) and os.path.normpath(path) != '.'


def det_deploy_paths(installdir):
    """
    Determine (hidden) paths next to installation directory, used while deploying a bwrap installation

    :param installdir: final installation directory
    :return: tuple with path for new installation directory, and path for old installation directory
    """
    parent_dir, name = os.path.split(installdir)
    new_dir = os.path.join(parent_dir, f'.{name}{BWRAP_DEPLOY_NEW_SUFFIX}')
    old_dir = os.path.join(parent_dir, f'.{name}{BWRAP_DEPLOY_OLD_SUFFIX}')
    return new_dir, old_dir


def stage_installdir(bwrap_installdir, installdir):
    """
    Copy bwrap installation directory next to its final location, while the old installation remains available,
    so replacing the old installation only requires renaming (swap) or hard linking (rsync);
    leftovers of an earlier (interrupted) deploy are cleaned up

    Always copy (never rename), so the bwrap installation directory is kept: deploying again (e.g. after an
    interrupted deploy) always works, and only read access is needed (when deploying as another account).

    :param bwrap_installdir: installation directory in bwrap install path
    :param installdir: final installation directory
    :return: list of directories left behind by an earlier deploy that must be removed after replacing
             the installation directory
    """
    new_dir, old_dir = det_deploy_paths(installdir)

    # a new installation directory left behind by an earlier (interrupted) deploy is a copy, so it can be removed
    if os.path.lexists(new_dir):
        _log.info(f"Removing {new_dir}, left behind by an earlier deploy")
        remove_dir(new_dir)

    # an old installation directory left behind by an earlier (interrupted) deploy:
    # - if the installation directory exists, the earlier deploy was interrupted after replacing it,
    #   so the old installation is superseded, and it must be removed since it is in the way
    # - if not, the earlier deploy was interrupted while replacing it, so it is the only copy of the previous
    #   installation, which is only removed once the new installation is in place
    superseded = []
    if os.path.lexists(old_dir):
        if os.path.lexists(installdir):
            _log.info(f"Removing {old_dir}, superseded old installation left behind by an earlier deploy")
            remove_dir(old_dir)
        else:
            _log.info(f"Keeping {old_dir}, previous installation left behind by an earlier deploy, "
                      "until the new installation is in place")
            superseded.append(old_dir)

    # parent directories are created when copying
    copy_dir(bwrap_installdir, new_dir, symlinks=True)

    return superseded


def replace_installdir(installdir, method=BWRAP_DEPLOY_SWAP):
    """
    Replace the old installation with the new one that was staged next to it (see stage_installdir),
    using the specified method:
    - swap: rename both (so the installation is only unavailable very briefly)
    - rsync: replace files one by one (atomically) with rsync, using hard links

    :param installdir: final installation directory
    :param method: method to replace the old installation (see BWRAP_DEPLOY_METHODS)
    :return: list of directories that are no longer needed, to be removed by the caller;
             not removed here since that can take a while, and the module files must be put in place first
    """
    new_dir, old_dir = det_deploy_paths(installdir)
    if method == BWRAP_DEPLOY_RSYNC:
        return rsync_installdir(new_dir, installdir)
    return swap_installdir(new_dir, installdir, old_dir)


def remove_path(path, reason):
    """
    Remove file or directory that is no longer needed while deploying;
    failing to remove it is not fatal (e.g. files on NFS that are still in use), only a warning is printed

    :param path: file or directory to remove
    :param reason: why it is removed (for log message)
    :return: whether it was removed
    """
    _log.info(f"Removing {path}, {reason}")
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            remove_dir(path)
        else:
            remove_file(path)
    except EasyBuildError as err:
        print_warning(f"Failed to remove {path}: {err}", log=_log)
        return False
    return True


def swap_installdir(new_dir, installdir, old_dir):
    """
    Replace installation directory by new one, by renaming both

    :param new_dir: new installation directory (on same filesystem as installdir)
    :param installdir: installation directory to replace
    :param old_dir: path to rename old installation directory to
    :return: list with old installation directory if there was one, which is no longer needed
    """
    # an empty installation directory (e.g. the mount target created by --bwrap for a new installation)
    # can be replaced directly by renaming
    is_empty_dir = os.path.isdir(installdir) and not os.path.islink(installdir) and not os.listdir(installdir)
    if os.path.lexists(installdir) and not is_empty_dir:
        rename_path(installdir, old_dir, descr='old installation')
        try:
            rename_path(new_dir, installdir, descr='new installation')
        except EasyBuildError as err:
            # put old installation back
            try:
                rename_path(old_dir, installdir, descr='old installation')
            except EasyBuildError as err2:
                raise EasyBuildError(f"{err.msg}; {err2.msg}; "
                                     f"new installation is in {new_dir}, old installation is in {old_dir}") from err2
            raise EasyBuildError(f"{err.msg} (old installation was put back)") from err
        return [old_dir]

    if is_empty_dir:
        _log.info(f"Existing {installdir} is an empty directory, so replacing it directly")
    rename_path(new_dir, installdir, descr='new installation')
    return []


def rsync_installdir(new_dir, installdir):
    """
    Replace contents of installation directory by those of new one, file by file (atomically) with rsync:
    files are hard linked from the new installation directory (so nothing is copied), and extraneous files
    are only removed at the end

    :param new_dir: new installation directory (on same filesystem as installdir)
    :param installdir: installation directory to update
    :return: list with new installation directory, which is no longer needed (its files are hard linked)
    """
    # rsync can not write in a read-only installation directory (--read-only-installdir);
    # permissions are set to those of the new installation directory by rsync
    if os.path.isdir(installdir) and not os.access(installdir, os.W_OK):
        if build_option('extended_dry_run'):
            dry_run_msg(f"made directories in {installdir} writable")
        else:
            adjust_permissions(installdir, stat.S_IWUSR, add=True, onlydirs=True, recursive=True, relative=True)

    cmd = ['rsync', '--archive', '--delete-after', f'--link-dest={new_dir}/', f'{new_dir}/', f'{installdir}/']
    try:
        run_shell_cmd(cmd, with_hooks=False, use_bash=False)
    except RunShellCmdError as err:
        # report failed command like EasyBuild does for builds (with path to file with full output)
        err.print()
        raise EasyBuildError(f"Failed to update {installdir} with rsync (old and new files may be mixed, "
                             f"new installation directory {new_dir} is kept)") from err
    _log.info(f"Updated {installdir} with contents of {new_dir} using rsync")

    return [new_dir]


def stage_module_file(bwrap_mod_path, new_path):
    """
    Copy bwrap module file (or symlink to module file) next to its final location,
    so it can be put in place (atomically) by renaming it

    :param bwrap_mod_path: path to module file (or symlink) in bwrap install path
    :param new_path: path to copy module file (or symlink) to, next to its final location
    """
    mod_dir = os.path.dirname(new_path)
    if os.path.lexists(new_path):
        _log.info(f"Removing {new_path}, left behind by an earlier deploy")
        remove_file(new_path)

    if os.path.islink(bwrap_mod_path):
        # copy_file only copies broken symlinks as symlinks
        target = os.readlink(bwrap_mod_path)
        if build_option('extended_dry_run'):
            dry_run_msg(f"created symlink {new_path} to {target}")
        else:
            mkdir(mod_dir, parents=True)
            symlink(target, new_path, use_abspath_source=False)
    else:
        # parent directories are created when copying
        copy_file(bwrap_mod_path, new_path)


def check_bwrap_deploy(bwrap_installpath, method, successful_only=False):
    """
    Check whether installations done with --bwrap in specified bwrap install path can be deployed:
    the bwrap_info.json file must be valid, the installations must have been built for the install paths EasyBuild
    is configured with, and all of them must have been completed successfully (unless successful_only is set)

    :param bwrap_installpath: bwrap install path
    :param method: method to replace old installation directories (see BWRAP_DEPLOY_METHODS)
    :param successful_only: only deploy installations that were completed successfully (others are skipped)
    :return: dict with info required for deploying: path to bwrap_info.json ('bwrap_infopath'),
             (bwrap) software and modules install paths ('installpath_software', 'installpath_modules',
             'bwrap_installpath_software', 'bwrap_installpath_modules'), and installations to deploy
             ('installations'): list of (installation subdirectory, paths to module files) pairs, in dependency order
    """
    if method == BWRAP_DEPLOY_RSYNC and not which('rsync', on_error=IGNORE):
        raise EasyBuildError("Command 'rsync' not found, required to deploy installations with rsync")

    bwrap_info = read_bwrap_info_file(bwrap_installpath)
    bwrap_infopath = os.path.join(bwrap_installpath, BWRAP_INFO_JSON)

    # deploy to the install paths EasyBuild is configured with (not just those in bwrap_info.json),
    # which must be the ones the installations were built for
    installpath_software = os.path.realpath(install_path(typ='software'))
    installpath_modules = os.path.realpath(install_path(typ='modules'))
    mismatches = [f"* {descr} install path: {bwrap_info[key]} (built for) vs {path} (configured)"
                  for descr, key, path in [('software', 'installpath_software', installpath_software),
                                           ('modules', 'installpath_modules', installpath_modules)]
                  if bwrap_info[key] != path]
    if mismatches:
        raise EasyBuildError(f"Installations in {bwrap_installpath} were built for other install paths than "
                             "EasyBuild is configured with:\n" + '\n'.join(mismatches))

    # installations to deploy, in dependency order, with paths to their module files
    installations = [(x['install_subdir'], [x['module_file']] + x['module_symlinks'])
                     for x in bwrap_info['installations']]
    all_mod_relpaths = [relpath for _, mod_relpaths in installations for relpath in mod_relpaths]

    # only deploy within the install paths
    invalid_paths = [x for x in [subdir for subdir, _ in installations] + all_mod_relpaths if not is_safe_relpath(x)]
    if invalid_paths:
        raise EasyBuildError(f"Invalid paths in {bwrap_infopath} (must be relative, without '..'): "
                             f"{', '.join(str(x) for x in invalid_paths)}")

    bwrap_installpath_software = bwrap_info['bwrap_installpath_software']
    bwrap_installpath_modules = bwrap_info['bwrap_installpath_modules']
    problems, skipped = [], []
    for subdir, _ in installations:
        bwrap_installdir = os.path.join(bwrap_installpath_software, subdir)
        # installations are marked as successful by EasyBuild in the bwrap namespace (see mark_bwrap_success)
        if not os.path.exists(det_success_marker(bwrap_installpath, subdir)):
            if successful_only:
                skipped.append(subdir)
            else:
                problems.append(f"* {subdir}: installation not completed successfully "
                                f"(not marked as successful in {os.path.join(bwrap_installpath, BWRAP_SUCCESS_DIR)})")
        elif not os.path.isdir(bwrap_installdir):
            problems.append(f"* {subdir}: installation directory {bwrap_installdir} not found")
    installations = [x for x in installations if x[0] not in skipped]
    for relpath in [relpath for _, mod_relpaths in installations for relpath in mod_relpaths]:
        if not os.path.lexists(os.path.join(bwrap_installpath_modules, relpath)):
            problems.append(f"* {relpath}: module file not found in {bwrap_installpath_modules}")
    if problems:
        raise EasyBuildError("Not deploying installations from %s:\n%s", bwrap_installpath, '\n'.join(problems))
    if skipped:
        if not installations:
            raise EasyBuildError(f"None of the installations in {bwrap_installpath} were completed successfully")
        print_warning("Not deploying installations that were not completed successfully (they are discarded):\n"
                      + '\n'.join(f"* {x}" for x in skipped), log=_log)

    return {
        'bwrap_infopath': bwrap_infopath,
        'installpath_software': installpath_software,
        'installpath_modules': installpath_modules,
        'bwrap_installpath_software': bwrap_installpath_software,
        'bwrap_installpath_modules': bwrap_installpath_modules,
        'installations': installations,
    }


def det_deploy_overview(bwrap_installpath, installations, deployed_subdirs, deployed_mods):
    """
    Determine overview of what was deployed already when deploying was not completed

    :param bwrap_installpath: bwrap install path
    :param installations: installations to deploy (see check_bwrap_deploy)
    :param deployed_subdirs: installation subdirectories that were deployed
    :param deployed_mods: paths to module files that were deployed
    :return: overview (string)
    """
    def list_txt(items):
        return ', '.join(items) or '(none)'

    not_deployed_subdirs = [subdir for subdir, _ in installations if subdir not in deployed_subdirs]
    not_deployed_mods = [relpath for _, mod_relpaths in installations for relpath in mod_relpaths
                         if relpath not in deployed_mods]
    # deploying again completes it (bwrap installations are copied, and leftovers of an interrupted deploy
    # are cleaned up)
    return (f"Deploying installations from {bwrap_installpath} was not completed:\n"
            f"* installations deployed: {list_txt(deployed_subdirs)}\n"
            f"* installations not (completely) deployed: {list_txt(not_deployed_subdirs)}\n"
            f"* module files deployed: {list_txt(deployed_mods)}\n"
            f"* module files not deployed: {list_txt(not_deployed_mods)}\n"
            "Once the cause of the problem is fixed, run EasyBuild with --bwrap-deploy again to complete it")


def cleanup_bwrap_installpath(bwrap_installpath):
    """
    Clean up bwrap install path after deploying: remove installations, module files, overlay work directories and
    success markers (deploy log files are kept)

    :param bwrap_installpath: bwrap install path
    """
    msg = f"cleaned up bwrap install path {bwrap_installpath}"
    if build_option('extended_dry_run'):
        print_msg(f"{msg} [DRY RUN]", log=_log)
        return

    variables = ConfigurationVariables()
    for subdir in [variables['subdir_software'], variables['subdir_modules'], BWRAP_WORKDIR, BWRAP_SUCCESS_DIR]:
        path = os.path.join(bwrap_installpath, subdir)
        if os.path.lexists(path):
            # make directories accessible and writable first: installation directories can be read-only
            # (--read-only-installdir), and overlayfs creates work directories without any permissions
            try:
                adjust_permissions(path, stat.S_IRWXU, add=True, onlydirs=True, recursive=True)
            except EasyBuildError as err:
                _log.info(f"Failed to make {path} accessible before removing it: {err}")
            if not remove_path(path, "cleaning up bwrap install path"):
                return
    print_msg(msg, log=_log)


@lock_bwrap_installpath
def deploy_bwrap(bwrap_installpath, logfile=None, method=BWRAP_DEPLOY_SWAP, cleanup=True, successful_only=False):
    """
    Deploy installations done with --bwrap in specified bwrap install path to their final location;
    only done if all installations were completed successfully, unless successful_only is set (see check_bwrap_deploy)

    :param bwrap_installpath: bwrap install path
    :param logfile: log file to copy to bwrap install path after deploying (temporary log file is removed afterwards)
    :param method: method to replace old installation directories (see BWRAP_DEPLOY_METHODS)
    :param cleanup: clean up bwrap install path after deploying (see cleanup_bwrap_installpath)
    :param successful_only: only deploy installations that were completed successfully (see check_bwrap_deploy)
    """
    info = check_bwrap_deploy(bwrap_installpath, method, successful_only=successful_only)
    installations = info['installations']

    dry_run_txt = ' [DRY RUN]' if build_option('dry_run') or build_option('extended_dry_run') else ''
    print_msg(f"deploying installations from {bwrap_installpath}{dry_run_txt}")

    # with --dry-run, only list what would be deployed (cfr. listing easyconfigs to install for a build);
    # with --extended-dry-run, every step is printed (as done for a build)
    if build_option('dry_run'):
        lines = [f"* {subdir} ({', '.join(mod_relpaths)})" for subdir, mod_relpaths in installations]
        print_msg("installations that would be deployed, with their module files:\n" + '\n'.join(lines),
                  prefix=False)
        return

    deployed_subdirs, deployed_mods = [], []
    # installation directory that is being copied next to, together with its module files
    # (if copying fails, the (partial) copy is removed)
    staging_installdir = None
    # copies of module files that are not put in place yet
    staged_mod_paths = []
    # lock for installation that is being deployed (same as for building it, so that is not done at the same time)
    lock_name = None
    use_locks = not (build_option('ignore_locks') or build_option('extended_dry_run'))
    try:
        # deploy installations one by one, in dependency order (so modules never load modules of dependencies
        # that are not there yet), so only one extra copy of an installation is needed at a time:
        # - copy installation next to its final location (slow part, doesn't change the old installation yet)
        # - copy module files next to their final location
        # - replace old installation, and put its module files in place right after (only renames in between,
        #   software first, so modules never point to software that is not there yet)
        # - remove what is no longer needed (old installation or copy)
        for subdir, mod_relpaths in installations:
            # if installation directory is a symlink, deploy to where it points to (as EasyBuild does for a build),
            # rather than replacing the symlink
            installdir = os.path.realpath(os.path.join(info['installpath_software'], subdir))
            print_msg(f"deploying {subdir}{dry_run_txt}", log=_log)
            if use_locks:
                # lock name is based on configured install path (not on real path), as for building
                name = os.path.join(install_path(typ='software'), subdir).replace('/', '_')
                check_lock(name)
                create_lock(name)
                # only remove lock if it was created here (not if it exists already)
                lock_name = name
            trace_msg(f"copying installation {subdir} next to {installdir}")
            staging_installdir = installdir
            bwrap_installdir = os.path.join(info['bwrap_installpath_software'], subdir)
            superseded = stage_installdir(bwrap_installdir, installdir)

            mod_paths = {relpath: os.path.join(info['installpath_modules'], relpath) for relpath in mod_relpaths}
            new_mod_paths = {}
            for relpath, mod_path in mod_paths.items():
                trace_msg(f"copying module file {relpath} next to {mod_path}")
                bwrap_mod_path = os.path.join(info['bwrap_installpath_modules'], relpath)
                # trailing '~' (backup file), so it is never picked up as a module file, by both Lmod and
                # Environment Modules (leading '.' alone is not enough, that only makes it a hidden module)
                new_mod_path, _ = det_deploy_paths(mod_path)
                new_mod_paths[relpath] = f"{new_mod_path}~"
                # added before copying, so a partial copy is also removed if copying fails
                staged_mod_paths.append(new_mod_paths[relpath])
                stage_module_file(bwrap_mod_path, new_mod_paths[relpath])
            staging_installdir = None

            trace_msg(f"putting installation in place: {subdir} -> {installdir}")
            superseded.extend(replace_installdir(installdir, method=method))
            deployed_subdirs.append(subdir)

            for relpath, mod_path in mod_paths.items():
                trace_msg(f"putting module file in place: {relpath} -> {mod_path}")
                rename_path(new_mod_paths[relpath], mod_path, descr='new module file')
                staged_mod_paths.remove(new_mod_paths[relpath])
                deployed_mods.append(relpath)

            # only clean up once installation and module files are in place (removing can take a while);
            # if deploying is interrupted before that, leftovers are cleaned up when deploying again
            for path in superseded:
                remove_path(path, "no longer needed after deploying")
            if lock_name:
                remove_lock(lock_name)
                lock_name = None

    except (EasyBuildError, KeyboardInterrupt) as err:
        overview = det_deploy_overview(bwrap_installpath, installations, deployed_subdirs, deployed_mods)

        # when interrupted (Ctrl-C), stop right away (no cleanup of copies), and keep it an interruption
        if isinstance(err, KeyboardInterrupt):
            print_warning(overview, log=_log)
            raise

        # if copying an installation or its module files failed, remove what was copied (e.g. to free up disk space)
        if staging_installdir:
            remove_path(det_deploy_paths(staging_installdir)[0], "since copying it or its module files failed")

        # remove copies of module files that were not put in place
        for new_mod_path in staged_mod_paths:
            remove_path(new_mod_path, "since deploying failed before putting it in place")

        raise EasyBuildError(f"{err.msg}\n{overview}") from err
    finally:
        # only release lock after cleanup, so another deploy can not stage files that are then removed here
        if lock_name:
            remove_lock(lock_name)

    # remove bwrap_info.json, so the same installations are not deployed twice
    # (its contents are kept in the log file)
    _log.info(f"Contents of {info['bwrap_infopath']}:\n{read_file(info['bwrap_infopath'])}")
    remove_file(info['bwrap_infopath'])

    print_msg(f"deployed {len(installations)} installation(s) with their module files{dry_run_txt}", log=_log)

    if cleanup:
        cleanup_bwrap_installpath(bwrap_installpath)

    if logfile and not build_option('extended_dry_run'):
        # failing to copy the log file is not fatal, since the installations are already deployed
        deploy_logfile = os.path.join(bwrap_installpath, f"easybuild-deploy-{time.strftime('%Y%m%d.%H%M%S')}.log")
        try:
            copy_file(logfile, deploy_logfile)
            print_msg(f"log file: {deploy_logfile}")
        except EasyBuildError as err:
            print_warning(f"Failed to copy log file {logfile} to {deploy_logfile}: {err}", log=_log)


def rerun_with_bwrap(args=None):
    """
    Rerun EasyBuild with bwrap

    :param args: command line arguments of EasyBuild run (default: sys.argv[1:])
    :return: exit code of EasyBuild run in bwrap namespace
    """
    if args is None:
        args = sys.argv[1:]
    eb_cmd = [sys.executable, '-m', EASYBUILD_MAIN] + args
    full_cmd = get_bwrap_info('bwrap_cmd') + eb_cmd + get_bwrap_info('bwrap_eb_options')

    _log.info(f'Rerunning EasyBuild with command: {" ".join(full_cmd)}')
    return subprocess.run(full_cmd).returncode


def deploy_after_bwrap(args=None):
    """
    Deploy installations done in bwrap namespace (--bwrap together with --bwrap-deploy),
    in a separate EasyBuild run outside of the bwrap namespace, as done with 'eb --bwrap-deploy'

    :param args: command line arguments of EasyBuild run (default: sys.argv[1:])
    :return: exit code of EasyBuild run for deploying
    """
    if args is None:
        args = sys.argv[1:]
    cmd = [sys.executable, '-m', EASYBUILD_MAIN] + args
    # bwrap install path may be set per easystack entry, so it can differ from the one on the command line
    cmd += ['--disable-bwrap', f"--bwrap-installpath={get_bwrap_info('bwrap_installpath')}"]

    _log.info(f'Deploying with command: {" ".join(cmd)}')
    return subprocess.run(cmd).returncode
