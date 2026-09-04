##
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
##
"""
Various test utility functions.

@author: Kenneth Hoste (Ghent University)
@author Caroline De Brouwer (Ghent University)
"""
import copy
import fileinput
import functools
import os
import re
import shutil
import sys
import stat
import tempfile
import unittest
from contextlib import contextmanager
from importlib import reload
from pathlib import Path
from typing import List, Optional, Pattern, Union

from test.framework import TEST_DIR, TEST_ECS_DIR, TEST_MODULES_DIR

import easybuild.tools.build_log as eb_build_log
import easybuild.tools.options as eboptions
import easybuild.tools.toolchain.utilities as tc_utils
import easybuild.tools.module_naming_scheme.toolchain as mns_toolchain
from easybuild.base import fancylogger
from easybuild.base.testing import TestCase
from easybuild.framework.easyconfig import easyconfig
from easybuild.framework.easyblock import EasyBlock
from easybuild.main import main
from easybuild.tools import config, LooseVersion
from easybuild.tools.config import GENERAL_CLASS, Singleton, module_classes
from easybuild.tools.configobj import ConfigObj
from easybuild.tools.environment import join_path_var, modify_env
from easybuild.tools.filetools import adjust_permissions, copy_dir, mkdir, read_file, which, write_file
from easybuild.tools.modules import curr_module_paths, modules_tool, ModulesTool, reset_module_caches
from easybuild.tools.options import CONFIG_ENV_VAR_PREFIX, EasyBuildOptions, set_tmpdir


# make sure tests are robust against any non-default configuration settings;
# involves ignoring any existing configuration files that are picked up, and cleaning the environment
# this is tackled here rather than in suite.py, to make sure this is also done when test modules are ran separately

def remove_easybuild_environment_config_variables(exception=None):
    """clean up environment from unwanted $EASYBUILD_X env vars"""
    for key in list(os.environ):
        if key.startswith(f'{CONFIG_ENV_VAR_PREFIX}_') and key != exception:
            del os.environ[key]


# Ignore cmdline args as those are meant for the unittest framework
# ignore any existing configuration files
remove_easybuild_environment_config_variables()
go = EasyBuildOptions(go_args=[], go_useconfigfiles=False)
os.environ['EASYBUILD_IGNORECONFIGFILES'] = ','.join(go.options.configfiles)

# redefine $TEST_EASYBUILD_X env vars as $EASYBUILD_X
test_env_var_prefix = 'TEST_EASYBUILD_'
for key in list(os.environ):
    if key.startswith(test_env_var_prefix):
        val = os.environ[key]
        del os.environ[key]
        newkey = '%s_%s' % (CONFIG_ENV_VAR_PREFIX, key[len(test_env_var_prefix):])
        os.environ[newkey] = val


class EnhancedTestCase(TestCase):
    """Enhanced test case, provides extra functionality (e.g. an assertRaisesRegex method)."""

    def purge_environment(self):
        """Remove any leftover easybuild variables"""
        # retain $EASYBUILD_IGNORECONFIGFILES, to make sure the test is isolated from system-wide config files!
        remove_easybuild_environment_config_variables(exception='EASYBUILD_IGNORECONFIGFILES')

    def setUp(self):
        """Set up testcase."""
        super().setUp()

        # make sure option parser doesn't pick up any cmdline arguments/options
        while len(sys.argv) > 1:
            sys.argv.pop()

        # keep track of log handlers
        log = fancylogger.getLogger(fname=False)
        self.orig_log_handlers = log.handlers[:]

        log.info("setting up test %s" % self.id())

        self.orig_tmpdir = tempfile.gettempdir()
        # use a subdirectory for this test (which we can clean up easily after the test completes)
        self.test_prefix = set_tmpdir()

        self.log = fancylogger.getLogger(self.__class__.__name__, fname=False)
        fd, self.logfile = tempfile.mkstemp(suffix='.log', prefix='eb-test-')
        os.close(fd)
        self.cwd = os.getcwd()

        # keep track of original environment to restore after tests
        self._initial_environ = copy.deepcopy(os.environ)

        # keep track of original environment/Python search path to restore
        self.orig_sys_path = sys.path[:]

        self.test_sourcepath = os.path.join(TEST_DIR, 'sandbox', 'sources')
        self.test_sourcepath_data = os.path.join(TEST_DIR, 'sandbox', 'data_sources')
        os.environ['EASYBUILD_SOURCEPATH'] = self.test_sourcepath
        os.environ['EASYBUILD_SOURCEPATH_DATA'] = self.test_sourcepath_data
        os.environ['EASYBUILD_PREFIX'] = self.test_prefix
        self.test_buildpath = tempfile.mkdtemp()
        os.environ['EASYBUILD_BUILDPATH'] = self.test_buildpath
        self.test_installpath = tempfile.mkdtemp()
        os.environ['EASYBUILD_INSTALLPATH'] = self.test_installpath

        # make sure that the tests only pick up easyconfigs provided with the tests
        os.environ['EASYBUILD_ROBOT_PATHS'] = str(TEST_ECS_DIR)

        # make sure that the EasyBuild installation is still known even if we purge an EB module
        if os.getenv('EB_SCRIPT_PATH') is None:
            eb_path = which('eb')
            if eb_path is not None:
                os.environ['EB_SCRIPT_PATH'] = eb_path

        # disable progress bars when running the tests,
        # since it messes with test suite progress output when test installations are performed
        os.environ['EASYBUILD_DISABLE_SHOW_PROGRESS_BAR'] = '1'
        # Also disable trace output to keep stdout clean during tests
        os.environ['EASYBUILD_DISABLE_TRACE'] = '1'
        # Disable color output to ensure that stdout is clean during tests
        os.environ['EASYBUILD_OUTPUT_STYLE'] = 'no_color'

        # Store the environment as setup (including the above paths) for tests to restore
        self.orig_environ = copy.deepcopy(os.environ)

        # make sure no deprecated behaviour is being triggered (unless intended by the test)
        self.orig_current_version = eb_build_log.CURRENT_VERSION
        self.disallow_deprecated_behaviour()

        init_config()

        import easybuild
        # try to import easybuild.easyblocks(.generic) packages
        # it's OK if it fails here, but important to import first before fiddling with sys.path
        try:
            import easybuild.easyblocks
            import easybuild.easyblocks.generic
        except ImportError:
            pass

        # add sandbox to Python search path, update namespace packages
        testdir_sandbox = os.path.join(TEST_DIR, 'sandbox')
        sys.path.append(testdir_sandbox)

        # required to make sure the 'easybuild' dir in the sandbox is picked up;
        # this relates to the other 'reload' statements below
        reload(easybuild)

        # required to 'reset' easybuild.tools.module_naming_scheme namespace
        reload(easybuild.tools)
        reload(easybuild.tools.module_naming_scheme)

        # remove any entries in Python search path that seem to provide easyblocks (except the sandbox)
        for path in sys.path[:]:
            if os.path.exists(os.path.join(path, 'easybuild', 'easyblocks', '__init__.py')):
                if not os.path.samefile(path, testdir_sandbox):
                    sys.path.remove(path)

        # hard inject location to (generic) test easyblocks into Python search path
        # only prepending to sys.path is not enough due to 'pkgutil.extend_path' in easybuild/easyblocks/__init__.py
        easybuild.__path__.insert(0, os.path.join(testdir_sandbox, 'easybuild'))
        import easybuild.easyblocks
        test_easyblocks_path = os.path.join(testdir_sandbox, 'easybuild', 'easyblocks')
        easybuild.easyblocks.__path__.insert(0, test_easyblocks_path)
        reload(easybuild.easyblocks)

        import easybuild.easyblocks.generic
        test_easyblocks_path = os.path.join(test_easyblocks_path, 'generic')
        easybuild.easyblocks.generic.__path__.insert(0, test_easyblocks_path)
        reload(easybuild.easyblocks.generic)

        # kick out any paths that shouldn't be there for easybuild.easyblocks and easybuild.easyblocks.generic
        # to avoid that easyblocks picked up from other places cause trouble
        for pkg in ('easybuild.easyblocks', 'easybuild.easyblocks.generic'):
            for path in sys.modules[pkg].__path__[:]:
                if str(testdir_sandbox) not in path:
                    sys.modules[pkg].__path__.remove(path)

        # save values of $PATH & $PYTHONPATH, so they can be restored later
        # this is important in case EasyBuild was installed as a module, since that module may be unloaded,
        # for example due to changes to $MODULEPATH in case EasyBuild was installed in a module hierarchy
        # cfr. https://github.com/easybuilders/easybuild-framework/issues/1685
        self.env_path = os.environ.get('PATH')
        self.env_pythonpath = os.environ.get('PYTHONPATH')

        self.modtool: ModulesTool = modules_tool()
        self.reset_modulepath([TEST_MODULES_DIR])
        reset_module_caches()

    def disallow_deprecated_behaviour(self):
        """trip *all* log.deprecated statements by setting deprecation version ridiculously high"""
        os.environ['EASYBUILD_DEPRECATED'] = '10000000'
        eb_build_log.CURRENT_VERSION = os.environ['EASYBUILD_DEPRECATED']

    def allow_deprecated_behaviour(self):
        """Restore EasyBuild version to what it was originally, to allow triggering deprecated behaviour."""
        os.environ.pop('EASYBUILD_DEPRECATED', None)
        eb_build_log.CURRENT_VERSION = self.orig_current_version

    @contextmanager
    def temporarily_allow_deprecated_behaviour(self):
        self.allow_deprecated_behaviour()
        try:
            yield
        finally:
            self.disallow_deprecated_behaviour()

    @contextmanager
    def log_to_testlogfile(self):
        """Context manager class to capture log output in self.logfile for the scope used. Clears the file first"""
        open(self.logfile, 'w').close()  # Remove all contents
        fancylogger.logToFile(self.logfile)
        try:
            yield self.logfile
        finally:
            fancylogger.logToFile(self.logfile, enable=False)

    def tearDown(self):
        """Clean up after running testcase."""
        super().tearDown()

        self.log.info("Cleaning up for test %s", self.id())

        # go back to where we were before
        os.chdir(self.cwd)

        # restore original environment
        modify_env(os.environ, self.orig_environ, verbose=False)

        self.allow_deprecated_behaviour()

        # restore original Python search path
        sys.path[:] = self.orig_sys_path
        import easybuild.easyblocks
        reload(easybuild.easyblocks)
        import easybuild.easyblocks.generic
        reload(easybuild.easyblocks.generic)

        # remove any log handlers that were added (so that log files can be effectively removed)
        log = fancylogger.getLogger(fname=False)
        new_log_handlers = [h for h in log.handlers if h not in self.orig_log_handlers]
        for log_handler in new_log_handlers:
            log_handler.close()
            log.removeHandler(log_handler)

        # cleanup test tmp dir
        try:
            shutil.rmtree(self.test_prefix)
        except (OSError, IOError):
            pass

        # restore original 'parent' tmpdir
        for var in ['TMPDIR', 'TEMP', 'TMP']:
            os.environ[var] = self.orig_tmpdir

        # reset to make sure tempfile picks up new temporary directory to use
        tempfile.tempdir = None

    def restore_env_path_pythonpath(self):
        """
        Restore $PATH & $PYTHONPATH in environment using saved values.
        """
        if self.env_path is not None:
            os.environ['PATH'] = self.env_path
        if self.env_pythonpath is not None:
            os.environ['PYTHONPATH'] = self.env_pythonpath

    def reset_modulepath(self, modpaths):
        """Reset $MODULEPATH with specified paths."""
        for modpath in curr_module_paths():
            self.modtool.remove_module_path(modpath, set_mod_paths=False)
        # make very sure $MODULEPATH is totally empty
        # some paths may be left behind, e.g. when they contain environment variables
        # example: "module unuse Modules/$MODULE_VERSION/modulefiles" may not yield the desired result
        os.environ.pop('MODULEPATH', None)
        for modpath in modpaths:
            self.modtool.add_module_path(modpath, set_mod_paths=False)
        self.modtool.set_mod_paths()

    def eb_main(self, args, do_build=False, return_error=False, return_exit_code=False, logfile=None, verbose=False,
                raise_error=False, reset_env=True, testing=True, redo_init_config=True,
                clear_caches=True):
        """Helper method to call EasyBuild main function."""

        cleanup(clear_caches=clear_caches)

        # always run main in unit testing mode (which for example allows for using deprecated toolchains);
        # note: don't change 'args' value, which is passed by reference!
        main_args = [str(arg) if isinstance(arg, Path) else arg for arg in args] + ['--unit-testing-mode']

        myerr = None
        if logfile is None:
            logfile = self.logfile
        # clear log file
        if logfile:
            with open(logfile, 'w') as fh:
                fh.write('')

        env_before = copy.deepcopy(os.environ)

        exit_code = eb_build_log.EasyBuildExit.ERROR
        try:
            if '--fetch' in args:
                # The config sets modules_tool to None if --fetch is specified,
                # so do the same here to keep the behavior consistent
                modtool = None
            else:
                modtool = self.modtool
            try:
                exit_code = main(args=main_args, logfile=logfile, do_build=do_build, testing=testing, modtool=modtool)
            except SystemExit as err:
                # Ignore successful exits, i.e. `sys.exit(0)` on e.g. --help
                if err.code != 0:
                    myerr = err
                    exit_code = err.code

        except Exception as err:
            myerr = err
            if verbose:
                print("err: %s" % err)
            if isinstance(err, eb_build_log.EasyBuildError):
                exit_code = err.exit_code

        if logfile and os.path.exists(logfile):
            logtxt = read_file(logfile)
        else:
            logtxt = None

        os.chdir(self.cwd)

        if redo_init_config:
            # make sure config is reinitialized
            init_config(with_include=False, clear_caches=clear_caches)

        # restore environment to what it was before running main,
        # changes may have been made by eb_main (e.g. $TMPDIR & co)
        if reset_env:
            modify_env(os.environ, env_before, verbose=False)
            tempfile.tempdir = None

        if myerr and raise_error:
            raise myerr

        if return_error:
            if return_exit_code:
                return logtxt, exit_code, myerr
            return logtxt, myerr
        if return_exit_code:
            return logtxt, exit_code
        return logtxt

    def setup_hierarchical_modules(self):
        """Setup hierarchical modules to run tests on."""
        mod_prefix = os.path.join(self.test_installpath, 'modules', 'all')

        # simply copy module files under 'Core' and 'Compiler' to test install path
        # EasyBuild is responsible for making sure that the toolchain can be loaded using the short module name
        mkdir(mod_prefix, parents=True)
        for mod_subdir in ['Core', 'Compiler', 'MPI']:
            src_mod_path = TEST_MODULES_DIR / mod_subdir
            copy_dir(src_mod_path, os.path.join(mod_prefix, mod_subdir))

        # make sure only modules in a hierarchical scheme are available, mixing modules installed with
        # a flat scheme like EasyBuildMNS and a hierarhical one like HierarchicalMNS doesn't work
        self.reset_modulepath([mod_prefix, os.path.join(mod_prefix, 'Core')])

        # tweak use statements in modules to ensure correct paths
        mpi_pref = os.path.join(mod_prefix, 'MPI', 'GCC', '6.4.0-2.28', 'OpenMPI', '2.1.2')
        for modfile in [
            os.path.join(mod_prefix, 'Core', 'GCC', '6.4.0-2.28'),
            os.path.join(mod_prefix, 'Core', 'GCC', '4.9.3-2.25'),
            os.path.join(mod_prefix, 'Core', 'icc', '2016.1.150-GCC-4.9.3-2.25'),
            os.path.join(mod_prefix, 'Core', 'ifort', '2016.1.150-GCC-4.9.3-2.25'),
            os.path.join(mod_prefix, 'Compiler', 'GCC', '6.4.0-2.28', 'OpenMPI', '2.1.2'),
            os.path.join(mod_prefix, 'Compiler', 'intel', '2016.1.150-GCC-4.9.3-2.25', 'impi', '5.1.2.150'),
            os.path.join(mpi_pref, 'FFTW', '3.3.7'),
            os.path.join(mpi_pref, 'OpenBLAS', '0.2.20'),
            os.path.join(mpi_pref, 'ScaLAPACK', '2.0.2-OpenBLAS-0.2.20'),
        ]:
            for line in fileinput.input(modfile, inplace=1):
                line = re.sub(r"(module\s*use\s*)/tmp/modules/all",
                              r"\1%s/modules/all" % self.test_installpath,
                              line)
                sys.stdout.write(line)

        # make sure paths for 'module use' commands exist; required for modulecmd
        mod_subdirs = [
            os.path.join('Compiler', 'GCC', '6.4.0-2.28'),
            os.path.join('Compiler', 'GCC', '4.9.3-2.25'),
            os.path.join('Compiler', 'intel', '2016.1.150-GCC-4.9.3-2.25'),
            os.path.join('MPI', 'GCC', '6.4.0-2.28', 'OpenMPI', '2.1.2'),
            os.path.join('MPI', 'intel', '2016.1.150-GCC-4.9.3-2.25', 'impi', '5.1.2.150'),
        ]
        for mod_subdir in mod_subdirs:
            mkdir(os.path.join(mod_prefix, mod_subdir), parents=True)

    def setup_categorized_hmns_modules(self):
        """Setup categorized hierarchical modules to run tests on."""
        mod_prefix = os.path.join(self.test_installpath, 'modules', 'all')

        # simply copy module files under 'CategorizedHMNS/{Core,Compiler,MPI}' to test install path
        # EasyBuild is responsible for making sure that the toolchain can be loaded using the short module name
        mkdir(mod_prefix, parents=True)
        for mod_subdir in ['Core', 'Compiler', 'MPI']:
            src_mod_path = TEST_MODULES_DIR / 'CategorizedHMNS' / mod_subdir
            copy_dir(src_mod_path, os.path.join(mod_prefix, mod_subdir))
        # create empty module file directory to make Environment Modules <5.0 happy
        mpi_pref = os.path.join(mod_prefix, 'MPI', 'GCC', '6.4.0-2.28', 'OpenMPI', '2.1.2')
        mkdir(os.path.join(mpi_pref, 'base'))

        # make sure only modules in the CategorizedHMNS are available
        self.reset_modulepath([os.path.join(mod_prefix, 'Core', 'compiler'),
                               os.path.join(mod_prefix, 'Core', 'toolchain')])

        # tweak use statements in modules to ensure correct paths
        for modfile in [
            os.path.join(mod_prefix, 'Core', 'compiler', 'GCC', '6.4.0-2.28'),
            os.path.join(mod_prefix, 'Compiler', 'GCC', '6.4.0-2.28', 'mpi', 'OpenMPI', '2.1.2'),
        ]:
            for line in fileinput.input(modfile, inplace=1):
                line = re.sub(r"(module\s*use\s*)/tmp/modules/all",
                              r"\1%s/modules/all" % self.test_installpath,
                              line)
                sys.stdout.write(line)

    def setup_fake_binary(self, binary_name: str, content: Optional[str] = None) -> str:
        """Create an executable script with the given name and makes it available in $PATH

        Content is the scripts content (including shebang), defaults to a bash script that simply prints its arguments
        Return its full path.
        """
        if content is None:
            # Code for a bash script that prints each passed argument on a new line
            content = '#!/bin/bash\nfor arg in "$@"; do echo "$arg"; done'

        fake_path = os.path.join(self.test_prefix, 'fake')
        fake_binary = os.path.join(fake_path, binary_name)
        write_file(fake_binary, content)
        adjust_permissions(fake_binary, stat.S_IXUSR)
        paths = os.environ.get('PATH', '').split(os.path.pathsep)
        if fake_path not in paths:
            os.environ['PATH'] = join_path_var([fake_path] + paths)
        return fake_binary

    def assertMultiRegex(self, regexs: List[Union[str, Pattern]], txt: str,
                         multi_line: bool = False) -> None:
        """Helper function to assert presence of list of regex patterns in a text
        param: regexs: list of regex patterns to check for
        param: txt: text to check for regex patterns
        param: multi_line: if True, match ^/$ at the beginning/end of each line
        """
        for regex in regexs:
            if multi_line:
                self.assertRegex(txt, re.compile(regex, re.M))
            else:
                self.assertRegex(txt, regex)

    def assertNotMultiRegex(self, regexs: List[Union[str, Pattern]], txt: str,
                            multi_line: bool = True) -> None:
        """Helper function to assert absence of list of regex patterns in a text
        param: regexs: list of regex patterns to check for
        param: txt: text to check for regex patterns
        param: multi_line: if False, match ^/$ only at the beginning/end of the whole string
        """
        for regex in regexs:
            if multi_line:
                self.assertNotRegex(txt, re.compile(regex, re.M))
            else:
                self.assertNotRegex(txt, regex)


class TestLoaderFiltered(unittest.TestLoader):
    """Test load that supports filtering of tests based on name."""

    def loadTestsFromTestCase(self, test_case_class, filters):
        """Return a suite of all tests cases contained in test_case_class."""

        test_case_names = self.getTestCaseNames(test_case_class)
        test_cnt = len(test_case_names)
        retained_test_names = []
        if len(filters) > 0:
            for test_case_name in test_case_names:
                full_test_case_name = '%s.%s' % (test_case_class.__name__, test_case_name)
                if any(filt in full_test_case_name for filt in filters):
                    retained_test_names.append(test_case_name)

            retained_tests = ', '.join(retained_test_names)
            tup = (test_case_class.__name__, '|'.join(filters), len(retained_test_names), test_cnt, retained_tests)
            print("Filtered %s tests using '%s', retained %d/%d tests: %s" % tup)

            test_cases = [test_case_class(t) for t in retained_test_names]
        else:
            test_cases = [test_case_class(test_case_name) for test_case_name in test_case_names]

        return self.suiteClass(test_cases)


def cleanup(clear_caches=True):
    """Perform cleanup of singletons and caches."""

    # clear Singleton instances, to start afresh
    Singleton._instances.clear()

    # clear various caches, to start with a clean slate
    if clear_caches:
        tc_utils._initial_toolchain_instances.clear()
        easyconfig._easyconfigs_cache.clear()
        easyconfig._easyconfig_files_cache.clear()
        easyconfig.get_toolchain_hierarchy.clear()
        mns_toolchain._toolchain_details_cache.clear()

    # reset to make sure tempfile picks up new temporary directory to use
    tempfile.tempdir = None


def init_config(args=None, build_options=None, with_include=True, clear_caches=True):
    """(re)initialize configuration"""

    cleanup(clear_caches=clear_caches)

    if args is None:
        args = []  # Ignore cmdline args as those are meant for the unittest framework
    # initialize configuration so config.get_modules_tool function works
    eb_go = eboptions.parse_options(args=args, with_include=with_include)
    config.init(eb_go.options, eb_go.get_options_by_section('config'))

    # initialize default build options
    options = {
        'extended_dry_run': False,
        'external_modules_metadata': ConfigObj(),
        'local_var_naming_check': 'error',
        'show_progress_bar': False,
        'orig_modules_tool': eb_go.orig_modules_tool,
        'output_style': 'no_color',
        'silence_deprecation_warnings': eb_go.options.silence_deprecation_warnings,
        'suffix_modules_path': GENERAL_CLASS,
        'trace': False,
        'unit_testing_mode': True,
        'valid_module_classes': module_classes(),
        'valid_stops': [x[0] for x in EasyBlock.get_steps()],
    }

    if build_options is not None:
        options.update(build_options)

    config.init_build_options(build_options=options)

    return eb_go.options


def find_full_path(base_path, trim=(lambda x: x)):
    """
    Determine full path for given base path by looking in sys.path and PYTHONPATH.
    trim: a function that takes a path and returns a trimmed version of that path
    """

    full_path = None

    pythonpath = os.getenv('PYTHONPATH')
    if pythonpath:
        pythonpath = pythonpath.split(':')
    else:
        pythonpath = []
    for path in sys.path + pythonpath:
        tmp_path = os.path.join(trim(path), base_path)
        if os.path.exists(tmp_path):
            full_path = tmp_path
            break

    return full_path


def skip_silently(test_item):
    """Decorator to turn a test into a no-op"""
    @functools.wraps(test_item)
    def skip_wrapper(*_args, **_kwargs):
        return
    return skip_wrapper


def skip_never(test_item):
    """Decorator to not skip a test"""
    return test_item


def skip_silentCI_unless(condition, reason):
    """Decorator to skip a test if the condition is met.

    On CI the test is turned into a no-op to avoid any output."""
    if 'CI' in os.environ:
        return skip_never if condition else skip_silently
    else:
        return unittest.skipUnless(condition, reason)


def requires_pycodestyle():
    """Decorator to skip a test if pycodestyle is not available."""
    try:
        import pycodestyle  # noqa # pylint:disable=unused-import
        ok = True
    except ImportError:
        ok = False
    return unittest.skipUnless(ok, "no pycodestyle available")


def requires_autopep8():
    """Decorator to skip a test if autopep8 is not available."""
    try:
        import autopep8  # noqa # pylint:disable=unused-import
        ok = True
    except ImportError:
        ok = False
    return unittest.skipUnless(ok, "autopep8 is not available")


def requires_GC3Pie():
    """Decorator to skip a test if GC3Pie is not available."""
    try:
        import gc3libs  # noqa # pylint:disable=unused-import
        ok = True
    except ImportError:
        ok = False
    if LooseVersion(sys.version) < '3.11':
        return unittest.skipUnless(ok, "GC3Pie not available")
    else:
        # GC3Pie not available for Python 3.11 so silently skip:
        # https://github.com/gc3pie/gc3pie/issues/674
        return skip_silentCI_unless(ok, "GC3Pie not available")


def requires_graphviz():
    try:
        import graphviz  # noqa # pylint:disable=unused-import
        ok = True
    except ImportError:
        ok = False
    return unittest.skipUnless(ok, "graphviz is not available")


def requires_pysvn():
    """Decorator to skip a test if PySVN is not available."""
    try:
        from pysvn import ClientError  # noqa
        ok = True
    except ImportError:
        ok = False
    # For CI skip silently, not easy enough to install,
    # see https://github.com/leafvmaple/pysvn/issues/1
    return skip_silentCI_unless(ok, "PySVN is not available, use e.g. apt-get install python3-svn")


def requires_PyYAML():
    try:
        import yaml  # noqa # pylint:disable=unused-import
        ok = True
    except ImportError:
        ok = False
    return unittest.skipUnless(ok, "PyYAML is not available")
