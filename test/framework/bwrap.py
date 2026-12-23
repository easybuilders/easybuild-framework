# #
# Copyright 2026-2026 Ghent University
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
Unit tests for functionality in easybuild.tools.bwrap

@author: Samuel Moors (Vrije Universiteit Brussel)
"""
import errno
import glob
import json
import os
import stat
import sys
from test.framework import TEST_ECS_DIR
from test.framework.utilities import EnhancedTestCase, TestLoaderFiltered, init_config
from unittest import TextTestRunner

from easybuild.framework.easyconfig.tools import parse_easyconfigs
from easybuild.tools.build_log import EasyBuildError
import easybuild.tools.bwrap as bwrap
from easybuild.tools.bwrap import check_bwrap_config, deploy_bwrap, det_install_subdirs, det_installations
from easybuild.tools.bwrap import det_module_files, get_bwrap_info, prepare_bwrap, set_bwrap_info, update_bwrap_info
from easybuild.tools.filetools import mkdir, read_file, symlink, write_file
from easybuild.tools.modules import Lmod
from easybuild.tools.robot import resolve_dependencies


class BwrapTest(EnhancedTestCase):
    """Tests for bwrap support"""

    def test_check_bwrap_config(self):
        """Test check_bwrap_config function."""
        bwrap._bwrap_config.clear()
        init_config()
        check_bwrap_config('/tmp/bwrap')
        self.assertEqual(get_bwrap_info('bwrap_installpath'), '/tmp/bwrap')
        # same configuration is fine (e.g. for next easystack entry)
        check_bwrap_config('/tmp/bwrap')

        # different configuration is not, all differences are listed in the error
        init_config(args=['--installpath-software=%s' % self.test_prefix])
        error_pattern = (r"must be the same for all easystack entries:\n"
                         r"\* bwrap-installpath: /tmp/bwrap vs /tmp/other\n"
                         r"\* installpath-software: .* vs .*$")
        self.assertRaisesRegex(EasyBuildError, error_pattern, check_bwrap_config, '/tmp/other')
        bwrap._bwrap_config.clear()

    def test_det_install_subdirs(self):
        """Test det_install_subdirs function."""
        hwloc_ec = os.path.join(TEST_ECS_DIR, 'h', 'hwloc', 'hwloc-1.11.8-GCC-6.4.0-2.28.eb')

        # install subdirs must not depend on the module naming scheme (cfr. module subdirs with HMNS)
        for mns in ['EasyBuildMNS', 'HierarchicalMNS']:
            os.environ['EASYBUILD_MODULE_NAMING_SCHEME'] = mns
            init_config(build_options={'robot_path': TEST_ECS_DIR})
            ecs, _ = parse_easyconfigs([(hwloc_ec, False)])
            specs = resolve_dependencies(ecs, self.modtool, retain_all_deps=True)
            self.assertCountEqual(det_install_subdirs(specs), ['GCC/6.4.0-2.28', 'hwloc/1.11.8-GCC-6.4.0-2.28'])

        # dummy entries for dependencies without an easyconfig are skipped,
        # easyconfigs with data_sources are not supported (all of them are listed in the error)
        specs = [{'ec': None, 'spec': None}]
        self.assertEqual(det_install_subdirs(specs), [])
        specs.extend({'ec': {'data_sources': ['data.tar.gz']}, 'spec': f'data{i}.eb'} for i in (1, 2))
        error_pattern = r"'data_sources' is not supported \(yet\) with --bwrap:\n\* data1.eb\n\* data2.eb$"
        self.assertRaisesRegex(EasyBuildError, error_pattern, det_install_subdirs, specs)

    def test_det_module_files(self):
        """Test det_module_files function."""
        hwloc_ec = os.path.join(TEST_ECS_DIR, 'h', 'hwloc', 'hwloc-1.11.8-GCC-6.4.0-2.28.eb')

        # module file paths depend on module naming scheme, modules path suffix and module syntax;
        test_cases = [
            ('EasyBuildMNS', 'Tcl', 'all', (['all/GCC/6.4.0-2.28', 'all/hwloc/1.11.8-GCC-6.4.0-2.28'],
                                            ['compiler/GCC/6.4.0-2.28', 'system/hwloc/1.11.8-GCC-6.4.0-2.28'])),
            ('HierarchicalMNS', 'Tcl', 'foo',
             (['foo/Compiler/GCC/6.4.0-2.28/hwloc/1.11.8', 'foo/Core/GCC/6.4.0-2.28'],
              # symlinks in moduleclass subdirectories are not used with HMNS
              [])),
        ]
        # Lua module syntax requires Lmod
        if isinstance(self.modtool, Lmod):
            test_cases.append(('HierarchicalMNS', 'Lua', 'all',
                               (['all/Compiler/GCC/6.4.0-2.28/hwloc/1.11.8.lua', 'all/Core/GCC/6.4.0-2.28.lua'], [])))
        for mns, syntax, suffix, (expected_files, expected_symlinks) in test_cases:
            os.environ['EASYBUILD_MODULE_NAMING_SCHEME'] = mns
            init_config(args=['--module-syntax=%s' % syntax],
                        build_options={'robot_path': TEST_ECS_DIR, 'suffix_modules_path': suffix})
            ecs, _ = parse_easyconfigs([(hwloc_ec, False)])
            specs = resolve_dependencies(ecs, self.modtool, retain_all_deps=True)
            module_files, module_symlinks = det_module_files(specs)
            self.assertCountEqual(module_files, expected_files)
            self.assertCountEqual(module_symlinks, expected_symlinks)

        # dummy entries for dependencies without an easyconfig are skipped
        self.assertEqual(det_module_files([{'ec': None, 'full_mod_name': 'foo/1.0'}]), ([], []))

    def test_det_installations(self):
        """Test det_installations function."""
        hwloc_ec = os.path.join(TEST_ECS_DIR, 'h', 'hwloc', 'hwloc-1.11.8-GCC-6.4.0-2.28.eb')
        os.environ['EASYBUILD_MODULE_NAMING_SCHEME'] = 'EasyBuildMNS'
        init_config(args=['--module-syntax=Tcl'], build_options={'robot_path': TEST_ECS_DIR})
        ecs, _ = parse_easyconfigs([(hwloc_ec, False)])
        specs = resolve_dependencies(ecs, self.modtool, retain_all_deps=True)

        # installations with their module files, in dependency order; dummy entries are skipped
        gcc = {
            'install_subdir': 'GCC/6.4.0-2.28',
            'module_file': 'all/GCC/6.4.0-2.28',
            'module_symlinks': ['compiler/GCC/6.4.0-2.28'],
        }
        hwloc = {
            'install_subdir': 'hwloc/1.11.8-GCC-6.4.0-2.28',
            'module_file': 'all/hwloc/1.11.8-GCC-6.4.0-2.28',
            'module_symlinks': ['system/hwloc/1.11.8-GCC-6.4.0-2.28'],
        }
        self.assertEqual(det_installations([{'ec': None}] + specs), [gcc, hwloc])

        # updating keeps the order, without duplicates (e.g. for multiple easystack entries)
        orig_installations = get_bwrap_info('installations')
        try:
            set_bwrap_info('installations', [])
            update_bwrap_info('installations', [gcc])
            update_bwrap_info('installations', [gcc, hwloc])
            self.assertEqual(get_bwrap_info('installations'), [gcc, hwloc])
        finally:
            set_bwrap_info('installations', orig_installations)

    def test_prepare_bwrap(self):
        """Test prepare_bwrap function."""
        installpath = os.path.realpath(os.path.join(self.test_prefix, 'install'))
        software = os.path.join(installpath, 'software')
        modules = os.path.join(installpath, 'modules')
        bwrap_installpath = os.path.join(self.test_prefix, 'bwrap')
        bwrap_software = os.path.join(bwrap_installpath, 'software')
        bwrap_modules = os.path.join(bwrap_installpath, 'modules')
        bwrap_workdir = os.path.join(bwrap_installpath, 'workdir')

        init_config(args=['--installpath=%s' % installpath])

        # install paths must exist or be created
        mkdir(installpath, parents=True)
        os.chmod(installpath, stat.S_IRUSR | stat.S_IXUSR)
        try:
            error_pattern = "software install path .*/software does not exist and could not be created"
            self.assertRaisesRegex(EasyBuildError, error_pattern, prepare_bwrap, bwrap_installpath)
        finally:
            os.chmod(installpath, stat.S_IRWXU)

        # writable install paths: bind mounts, existing modules are copied to bwrap install path
        write_file(os.path.join(modules, 'all', 'foo', '0.9.lua'), '')
        installations = [
            {'install_subdir': 'foo/1.0', 'module_file': 'all/foo/1.0.lua', 'module_symlinks': ['tools/foo/1.0.lua']},
            {'install_subdir': 'bar/2.0', 'module_file': 'all/bar/2.0.lua', 'module_symlinks': []},
        ]
        set_bwrap_info('installations', installations)
        with self.mocked_stdout_stderr():
            prepare_bwrap(bwrap_installpath)
        expected = [
            'bwrap', '--dev-bind', '/', '/',
            '--bind', bwrap_modules, modules,
            '--bind', os.path.join(bwrap_software, 'bar', '2.0'), os.path.join(software, 'bar', '2.0'),
            '--bind', os.path.join(bwrap_software, 'foo', '1.0'), os.path.join(software, 'foo', '1.0'),
        ]
        self.assertEqual(get_bwrap_info('bwrap_cmd'), expected)
        self.assertEqual(os.environ['EB_BWRAP_CMD'], ' '.join(expected))
        bwrap_info = json.loads(read_file(os.path.join(bwrap_installpath, 'bwrap_info.json')))
        self.assertEqual(bwrap_info['bwrap_cmd'], expected)
        self.assertEqual(bwrap_info['installations'], installations)
        self.assertTrue(os.path.exists(os.path.join(bwrap_modules, 'all', 'foo', '0.9.lua')))

        # read-only install paths: overlays on the closest existing directory (only once per directory),
        # with parent directories mounted before their subdirectories;
        # existing modules are not copied, but the module directories are pre-created in the upper layer
        bwrap_installpath = os.path.join(self.test_prefix, 'bwrap_ro')
        bwrap_software = os.path.join(bwrap_installpath, 'software')
        bwrap_modules = os.path.join(bwrap_installpath, 'modules')
        bwrap_workdir = os.path.join(bwrap_installpath, 'workdir')
        set_bwrap_info('installations', [
            {'install_subdir': 'foo/2.0', 'module_file': 'all/foo/2.0.lua', 'module_symlinks': []},
            {'install_subdir': 'baz/1.0', 'module_file': 'all/baz/1.0.lua', 'module_symlinks': ['tools/baz/1.0.lua']},
        ])
        read_only_dirs = [os.path.join(software, 'foo'), software, modules]
        for path in read_only_dirs:
            os.chmod(path, stat.S_IRUSR | stat.S_IXUSR)
        try:
            with self.mocked_stdout_stderr():
                prepare_bwrap(bwrap_installpath)
        finally:
            for path in read_only_dirs:
                os.chmod(path, stat.S_IRWXU)
        expected = [
            'bwrap', '--dev-bind', '/', '/',
            '--overlay-src', modules,
            '--overlay', bwrap_modules, os.path.join(bwrap_workdir, 'modules'), modules,
            '--overlay-src', software,
            '--overlay', bwrap_software, os.path.join(bwrap_workdir, 'software'), software,
            '--overlay-src', os.path.join(software, 'foo'),
            '--overlay', os.path.join(bwrap_software, 'foo'), os.path.join(bwrap_workdir, 'software', 'foo'),
            os.path.join(software, 'foo'),
        ]
        self.assertEqual(get_bwrap_info('bwrap_cmd'), expected)
        for subdir in [('all', 'foo'), ('all', 'baz'), ('tools', 'baz')]:
            self.assertTrue(os.path.isdir(os.path.join(bwrap_modules, *subdir)))
        self.assertFalse(os.path.exists(os.path.join(bwrap_modules, 'all', 'foo', '0.9.lua')))

    def test_deploy_bwrap(self):
        """Test deploy_bwrap function."""
        installpath = os.path.join(self.test_prefix, 'install')
        software = os.path.join(installpath, 'software')
        modules = os.path.join(installpath, 'modules')
        bwrap_installpath = os.path.join(self.test_prefix, 'bwrap')
        bwrap_software = os.path.join(bwrap_installpath, 'software')
        bwrap_modules = os.path.join(bwrap_installpath, 'modules')
        bwrap_infopath = os.path.join(bwrap_installpath, 'bwrap_info.json')
        foo_installdir = os.path.join(software, 'foo', '1.0')
        foo_module = os.path.join(modules, 'all', 'foo', '1.0.lua')
        foo_symlink = os.path.join(modules, 'tools', 'foo', '1.0.lua')

        def setup():
            """Set up (read-only) old installation of foo, and bwrap installations of foo and bar"""
            if os.path.exists(foo_installdir):
                os.chmod(foo_installdir, stat.S_IRWXU)
            for path in [installpath, bwrap_installpath]:
                if os.path.exists(path):
                    self.assertTrue(path.startswith(self.test_prefix))
                    bwrap.remove_dir(path)
            write_file(os.path.join(foo_installdir, 'old.txt'), 'old')
            # empty installation directory, as created by --bwrap as mount target for a new installation
            mkdir(os.path.join(software, 'bar', '2.0'), parents=True)
            write_file(foo_module, 'old foo module')
            os.chmod(foo_installdir, stat.S_IRUSR | stat.S_IXUSR)
            for subdir in ['foo/1.0', 'bar/2.0']:
                write_file(os.path.join(bwrap_software, subdir, 'easybuild', 'easybuild.log'), 'log')
                write_file(os.path.join(bwrap_modules, 'all', subdir + '.lua'), f'new {subdir} module')
            write_file(os.path.join(bwrap_software, 'foo', '1.0', 'new.txt'), 'new')
            # symlinks to module files point to the final location
            mkdir(os.path.join(bwrap_modules, 'tools', 'foo'), parents=True)
            symlink(foo_module, os.path.join(bwrap_modules, 'tools', 'foo', '1.0.lua'))
            # existing module that was copied to the bwrap install path, must not be deployed
            write_file(os.path.join(bwrap_modules, 'all', 'baz', '1.0.lua'), 'other baz module')
            bwrap_info = {
                'bwrap_cmd': ['bwrap'],
                'installpath_software': software,
                'installpath_modules': modules,
                'bwrap_installpath_software': bwrap_software,
                'bwrap_installpath_modules': bwrap_modules,
                # foo/1.0 is a dependency of bar/2.0, so it is deployed first
                'installations': [
                    {'install_subdir': 'foo/1.0', 'module_file': 'all/foo/1.0.lua',
                     'module_symlinks': ['tools/foo/1.0.lua']},
                    {'install_subdir': 'bar/2.0', 'module_file': 'all/bar/2.0.lua', 'module_symlinks': []},
                ],
            }
            write_file(bwrap_infopath, json.dumps(bwrap_info))

        def check_deployed():
            """Check that bwrap installations have been deployed"""
            self.assertEqual(sorted(os.listdir(foo_installdir)), ['easybuild', 'new.txt'])
            self.assertEqual(sorted(os.listdir(os.path.join(software, 'foo'))), ['1.0'])
            self.assertEqual(sorted(os.listdir(os.path.join(software, 'bar'))), ['2.0'])
            self.assertEqual(read_file(foo_module), 'new foo/1.0 module')
            self.assertEqual(read_file(os.path.join(modules, 'all', 'bar', '2.0.lua')), 'new bar/2.0 module')
            self.assertEqual(sorted(os.listdir(os.path.join(modules, 'all', 'foo'))), ['1.0.lua'])
            self.assertEqual(os.readlink(foo_symlink), foo_module)
            self.assertFalse(os.path.exists(os.path.join(modules, 'all', 'baz')))
            self.assertFalse(os.path.exists(bwrap_infopath))
            self.assertTrue(os.path.exists(bwrap_infopath + '.deployed'))

        # unknown deploy method is reported before anything else
        error_pattern = "Unknown deploy method 'foo', should be one of: swap, rsync"
        self.assertRaisesRegex(EasyBuildError, error_pattern, deploy_bwrap, bwrap_installpath, method='foo')

        # nothing is deployed if any installation was not completed successfully
        setup()
        bwrap.remove_dir(os.path.join(bwrap_software, 'bar', '2.0', 'easybuild'))
        os.remove(os.path.join(bwrap_modules, 'tools', 'foo', '1.0.lua'))
        error_pattern = (r"Not deploying installations from .*\n"
                         r"\* bar/2.0: installation not completed successfully \(no 'easybuild' subdirectory .*\n"
                         r"\* tools/foo/1.0.lua: module file not found in")
        self.assertRaisesRegex(EasyBuildError, error_pattern, deploy_bwrap, bwrap_installpath)
        self.assertEqual(os.listdir(foo_installdir), ['old.txt'])
        self.assertEqual(read_file(foo_module), 'old foo module')
        self.assertEqual(os.listdir(os.path.join(software, 'bar', '2.0')), [])

        # installations are copied, so bwrap installation directories are kept
        setup()
        with self.mocked_stdout_stderr():
            deploy_bwrap(bwrap_installpath)
        check_deployed()
        self.assertTrue(os.path.exists(os.path.join(bwrap_software, 'foo', '1.0', 'new.txt')))

        # old installation (swap) or copy (rsync) is only removed once the module files are in place
        orig_remove_dir = bwrap.remove_dir
        for method, superseded in [('swap', '.1.0.eb-bwrap-old'), ('rsync', '.1.0.eb-bwrap-new')]:
            setup()
            foo_module_when_removed = []

            def fake_remove_dir(path):
                """Record contents of module file of foo/1.0 when removing superseded directory"""
                if path == os.path.join(software, 'foo', superseded):
                    foo_module_when_removed.append(read_file(foo_module))
                orig_remove_dir(path)

            bwrap.remove_dir = fake_remove_dir
            try:
                with self.mocked_stdout_stderr():
                    deploy_bwrap(bwrap_installpath, method=method)
            finally:
                bwrap.remove_dir = orig_remove_dir
            self.assertEqual(foo_module_when_removed, ['new foo/1.0 module'])
            check_deployed()

        # same installations can not be deployed twice
        self.assertRaisesRegex(EasyBuildError, "No bwrap_info.json found", deploy_bwrap, bwrap_installpath)

        # rsync method: files are replaced one by one, installation directory is not renamed;
        # copy next to installation directory is removed afterwards, also if it is read-only (--read-only-installdir)
        setup()
        foo_inode = os.stat(foo_installdir).st_ino
        bwrap_foo_installdir = os.path.join(bwrap_software, 'foo', '1.0')
        os.chmod(bwrap_foo_installdir, stat.S_IRUSR | stat.S_IXUSR)
        try:
            with self.mocked_stdout_stderr():
                deploy_bwrap(bwrap_installpath, method='rsync')
                stderr = self.get_stderr()
        finally:
            os.chmod(bwrap_foo_installdir, stat.S_IRWXU)
        self.assertEqual(stderr, '')
        check_deployed()
        self.assertEqual(os.stat(foo_installdir).st_ino, foo_inode)

        # rsync must be available
        setup()
        orig_path = os.environ['PATH']
        os.environ['PATH'] = ''
        try:
            with self.mocked_stdout_stderr():
                self.assertRaisesRegex(EasyBuildError, "Command 'rsync' not found", deploy_bwrap, bwrap_installpath,
                                       method='rsync')
        finally:
            os.environ['PATH'] = orig_path

        # failing swap: old installation is put back, or error mentions where both installations are
        orig_replace = os.replace

        def fake_replace_swap(src, dst):
            """Fake failure of renaming new installation (and of putting back the old one)"""
            if src.endswith('foo/.1.0.eb-bwrap-new') or (fail_restore and src.endswith('foo/.1.0.eb-bwrap-old')):
                raise OSError(errno.EACCES, os.strerror(errno.EACCES))
            orig_replace(src, dst)

        for fail_restore in (False, True):
            setup()
            os.replace = fake_replace_swap
            try:
                with self.mocked_stdout_stderr():
                    if fail_restore:
                        error_pattern = (r"; Failed to rename old installation .*/foo/.1.0.eb-bwrap-old to .*; "
                                         r"new installation is in .*/foo/.1.0.eb-bwrap-new")
                    else:
                        error_pattern = r"Failed to rename .*/foo/.1.0.eb-bwrap-new .*\(old installation was put back\)"
                    self.assertRaisesRegex(EasyBuildError, error_pattern, deploy_bwrap, bwrap_installpath)
            finally:
                os.replace = orig_replace
            if not fail_restore:
                self.assertEqual(os.listdir(foo_installdir), ['old.txt'])

        # error reports what was already deployed, and deploying again completes it
        # (also after failing to put the old installation back)
        error_pattern = (r"was not completed:\n"
                         r"\* installations deployed: \(none\)\n"
                         r"\* installations not \(completely\) deployed: foo/1.0, bar/2.0\n"
                         r"\* module files deployed: \(none\)\n"
                         r"\* module files not deployed: all/foo/1.0.lua, tools/foo/1.0.lua, all/bar/2.0.lua\n"
                         r"Run EasyBuild with --bwrap-deploy again to complete it")
        for fail_restore in (False, True):
            setup()
            os.replace = fake_replace_swap
            try:
                with self.mocked_stdout_stderr():
                    self.assertRaisesRegex(EasyBuildError, error_pattern, deploy_bwrap, bwrap_installpath)
            finally:
                os.replace = orig_replace
            with self.mocked_stdout_stderr():
                deploy_bwrap(bwrap_installpath)
            check_deployed()

        # each installation is deployed together with its module files, in dependency order:
        # if deploying bar/2.0 fails, foo/1.0 is completely deployed already
        def fake_replace_bar(src, dst):
            """Fake failure of renaming new installation of bar/2.0"""
            if src.endswith('bar/.2.0.eb-bwrap-new'):
                raise OSError(errno.EACCES, os.strerror(errno.EACCES))
            orig_replace(src, dst)

        setup()
        os.replace = fake_replace_bar
        try:
            with self.mocked_stdout_stderr():
                error_pattern = (r"was not completed:\n"
                                 r"\* installations deployed: foo/1.0\n"
                                 r"\* installations not \(completely\) deployed: bar/2.0\n"
                                 r"\* module files deployed: all/foo/1.0.lua, tools/foo/1.0.lua\n"
                                 r"\* module files not deployed: all/bar/2.0.lua\n")
                self.assertRaisesRegex(EasyBuildError, error_pattern, deploy_bwrap, bwrap_installpath)
        finally:
            os.replace = orig_replace
        self.assertEqual(sorted(os.listdir(foo_installdir)), ['easybuild', 'new.txt'])
        self.assertEqual(read_file(foo_module), 'new foo/1.0 module')
        # copy of module file of bar/2.0 was removed again
        self.assertEqual(os.listdir(os.path.join(modules, 'all', 'bar')), [])
        with self.mocked_stdout_stderr():
            deploy_bwrap(bwrap_installpath)
        check_deployed()

        # when interrupted (Ctrl-C), what was deployed already is reported too, and it remains an interruption
        def fake_replace_bar_interrupt(src, dst):
            """Fake interruption while renaming new installation of bar/2.0"""
            if src.endswith('bar/.2.0.eb-bwrap-new'):
                raise KeyboardInterrupt
            orig_replace(src, dst)

        setup()
        os.replace = fake_replace_bar_interrupt
        try:
            with self.mocked_stdout_stderr():
                self.assertRaises(KeyboardInterrupt, deploy_bwrap, bwrap_installpath)
                stderr = self.get_stderr()
        finally:
            os.replace = orig_replace
        regex = (r"WARNING: Deploying installations from .* was not completed:\n"
                 r"\* installations deployed: foo/1.0\n"
                 r"\* installations not \(completely\) deployed: bar/2.0\n"
                 r"\* module files deployed: all/foo/1.0.lua, tools/foo/1.0.lua\n"
                 r"\* module files not deployed: all/bar/2.0.lua\n")
        self.assertRegex(stderr, regex)
        with self.mocked_stdout_stderr():
            deploy_bwrap(bwrap_installpath)
        check_deployed()

        # installations are deployed one by one: if copying bar/2.0 fails, foo/1.0 is deployed already,
        # and the (partial) copy of bar/2.0 is removed, while the old bar/2.0 is left untouched
        setup()
        orig_copy_dir = bwrap.copy_dir

        def fake_copy_dir(path, target_path, **kwargs):
            """Fake failure of copying bar/2.0 (which is copied after foo/1.0 is deployed), after copying it"""
            orig_copy_dir(path, target_path, **kwargs)
            if target_path.endswith('bar/.2.0.eb-bwrap-new'):
                raise EasyBuildError("No space left on device")

        bwrap.copy_dir = fake_copy_dir
        try:
            with self.mocked_stdout_stderr():
                error_pattern = (r"No space left on device\n.*\n"
                                 r"\* installations deployed: foo/1.0\n"
                                 r"\* installations not \(completely\) deployed: bar/2.0\n")
                self.assertRaisesRegex(EasyBuildError, error_pattern, deploy_bwrap, bwrap_installpath)
        finally:
            bwrap.copy_dir = orig_copy_dir
        self.assertEqual(sorted(os.listdir(foo_installdir)), ['easybuild', 'new.txt'])
        self.assertEqual(read_file(foo_module), 'new foo/1.0 module')
        self.assertEqual(os.listdir(os.path.join(software, 'bar')), ['2.0'])
        self.assertEqual(os.listdir(os.path.join(software, 'bar', '2.0')), [])
        self.assertFalse(os.path.exists(os.path.join(modules, 'all', 'bar')))
        with self.mocked_stdout_stderr():
            deploy_bwrap(bwrap_installpath)
        check_deployed()

        # whiteouts are only searched for if overlays were used
        setup()
        found_whiteouts = []

        def fake_find_overlay_whiteouts(path):
            """Fake finding whiteouts"""
            found_whiteouts.append(path)
            return [os.path.join(path, 'removed.txt')]

        orig_find_overlay_whiteouts = bwrap.find_overlay_whiteouts
        bwrap.find_overlay_whiteouts = fake_find_overlay_whiteouts
        try:
            bwrap_info = json.loads(read_file(bwrap_infopath))
            bwrap_info['bwrap_cmd'].append('--overlay')
            write_file(bwrap_infopath, json.dumps(bwrap_info))
            error_pattern = r"\* bar/2.0: deleting files is not supported \(overlay whiteouts found: .*/removed.txt\)"
            self.assertRaisesRegex(EasyBuildError, error_pattern, deploy_bwrap, bwrap_installpath)
            self.assertEqual(len(found_whiteouts), 2)

            setup()
            found_whiteouts.clear()
            with self.mocked_stdout_stderr():
                deploy_bwrap(bwrap_installpath)
            self.assertEqual(found_whiteouts, [])
        finally:
            bwrap.find_overlay_whiteouts = orig_find_overlay_whiteouts

        # leftover new installation directory of an earlier deploy is removed (also if it is read-only),
        # leftover old installation directory must be removed first
        setup()
        leftover = os.path.join(software, 'foo', '.1.0.eb-bwrap-new')
        write_file(os.path.join(leftover, 'leftover.txt'), 'leftover')
        os.chmod(leftover, stat.S_IRUSR | stat.S_IXUSR)
        with self.mocked_stdout_stderr():
            deploy_bwrap(bwrap_installpath)
        check_deployed()

        # leftover old installation directory of an earlier deploy is removed:
        # before deploying if installation directory exists (interrupted after replacing it),
        # after deploying if not (interrupted while replacing it)
        for installdir_exists in (True, False):
            setup()
            leftover = os.path.join(software, 'foo', '.1.0.eb-bwrap-old')
            if installdir_exists:
                write_file(os.path.join(leftover, 'leftover.txt'), 'leftover')
            else:
                os.rename(foo_installdir, leftover)
            with self.mocked_stdout_stderr():
                deploy_bwrap(bwrap_installpath)
            check_deployed()

        # dry run: nothing is changed, but what would be done is printed
        def get_state():
            """Get all paths (with permissions) in install path and bwrap install path"""
            state = []
            for path in [installpath, bwrap_installpath]:
                for dirpath, dirnames, filenames in os.walk(path):
                    for name in dirnames + filenames:
                        entry = os.path.join(dirpath, name)
                        state.append((entry, os.lstat(entry).st_mode))
            return sorted(state)

        args = ['--experimental', '--bwrap-deploy', f'--bwrap-installpath={bwrap_installpath}', '--extended-dry-run']
        for method in ['swap', 'rsync']:
            setup()
            # leftovers that would be removed (not printed in the test environment, which is silent)
            write_file(os.path.join(software, 'foo', '.1.0.eb-bwrap-new', 'leftover.txt'), 'leftover')
            write_file(os.path.join(modules, 'all', 'foo', '.1.0.lua.eb-bwrap-new~'), 'leftover')
            state = get_state()
            with self.mocked_stdout_stderr():
                self.eb_main(args + [f'--bwrap-deploy-method={method}'], raise_error=True)
                stdout = self.get_stdout()
            self.assertEqual(get_state(), state)

            new_dir = os.path.join(software, 'foo', '.1.0.eb-bwrap-new')
            expected = [
                f"copied directory {os.path.join(bwrap_software, 'foo', '1.0')} to {new_dir}",
                f"copied file {os.path.join(bwrap_modules, 'all', 'foo', '1.0.lua')} to ",
                f"created symlink {os.path.join(modules, 'tools', 'foo', '.1.0.lua.eb-bwrap-new~')} to {foo_module}",
                f"renamed new module file {os.path.join(modules, 'tools', 'foo', '.1.0.lua.eb-bwrap-new~')} to ",
                f"renamed {bwrap_infopath} to {bwrap_infopath}.deployed",
                "dry run, so 2 installation(s) with their module files were not deployed",
            ]
            if method == 'swap':
                old_dir = os.path.join(software, 'foo', '.1.0.eb-bwrap-old')
                expected.extend([
                    f"renamed old installation {foo_installdir} to {old_dir}",
                    f"renamed new installation {new_dir} to {foo_installdir}",
                ])
            else:
                # rsync command is not printed in the test environment (which is silent)
                expected.append(f"made directories in {foo_installdir} writable")
            for line in expected:
                self.assertIn(line, stdout)
            self.assertNotIn("log file:", stdout)

        # --bwrap-deploy option
        setup()
        args = ['--experimental', '--bwrap-deploy', f'--bwrap-installpath={bwrap_installpath}']
        error_pattern = "--bwrap and --bwrap-deploy can not be used together"
        self.assertRaisesRegex(EasyBuildError, error_pattern, self.eb_main, args + ['--bwrap'], raise_error=True)
        os.environ['EB_BWRAP_CMD'] = 'bwrap'
        error_pattern = r"--bwrap-deploy can not be used in a bwrap namespace"
        self.assertRaisesRegex(EasyBuildError, error_pattern, self.eb_main, args, raise_error=True)
        del os.environ['EB_BWRAP_CMD']
        with self.mocked_stdout_stderr():
            self.eb_main(args, raise_error=True)
            stdout = self.get_stdout()
        check_deployed()

        # log file is copied to bwrap install path
        log_files = glob.glob(os.path.join(bwrap_installpath, 'easybuild-deploy-*.log'))
        self.assertEqual(len(log_files), 1)
        self.assertIn("deployed 2 installation(s) with their module files", read_file(log_files[0]))
        self.assertIn(f"== log file: {log_files[0]}", stdout)


def suite(loader=None):
    """ returns all the testcases in this module """
    if loader:
        return loader.loadTestsFromTestCase(BwrapTest)
    else:
        return TestLoaderFiltered().loadTestsFromTestCase(BwrapTest, sys.argv[1:])


if __name__ == '__main__':
    res = TextTestRunner(verbosity=1).run(suite())
    sys.exit(len(res.failures))
