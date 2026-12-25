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
from unittest import TextTestRunner, mock

from easybuild.framework.easyconfig.tools import parse_easyconfigs
from easybuild.tools.build_log import EasyBuildError
import easybuild.tools.bwrap as bwrap
from easybuild.tools.bwrap import check_bwrap_config, check_bwrap_jobs, deploy_bwrap, det_installations, get_bwrap_info
from easybuild.tools.bwrap import mark_bwrap_success, prepare_bwrap, set_bwrap_info, update_bwrap_info
from easybuild.tools.config import install_path
from easybuild.tools.filetools import adjust_permissions, det_lock_path, mkdir, read_file, remove_dir, symlink
from easybuild.tools.filetools import write_file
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

        # --module-only is not supported
        init_config(build_options={'module_only': True})
        error_pattern = r"--module-only is not supported with --bwrap, use .* \(--installpath-modules\) instead"
        self.assertRaisesRegex(EasyBuildError, error_pattern, check_bwrap_config, '/tmp/bwrap')
        self.assertEqual(bwrap._bwrap_config, {})

    def test_det_installations(self):
        """Test det_installations function."""
        hwloc_ec = os.path.join(TEST_ECS_DIR, 'h', 'hwloc', 'hwloc-1.11.8-GCC-6.4.0-2.28.eb')
        gcc_subdir, hwloc_subdir = 'GCC/6.4.0-2.28', 'hwloc/1.11.8-GCC-6.4.0-2.28'

        # installations with their module files, in dependency order;
        # install subdirs do not depend on the module naming scheme (cfr. module subdirs with HMNS),
        # module file paths depend on module naming scheme, modules path suffix and module syntax
        test_cases = [
            ('EasyBuildMNS', 'Tcl', 'all', [
                ('all/GCC/6.4.0-2.28', ['compiler/GCC/6.4.0-2.28']),
                ('all/hwloc/1.11.8-GCC-6.4.0-2.28', ['system/hwloc/1.11.8-GCC-6.4.0-2.28']),
            ]),
            # symlinks in moduleclass subdirectories are not used with HMNS
            ('HierarchicalMNS', 'Tcl', 'foo', [
                ('foo/Core/GCC/6.4.0-2.28', []),
                ('foo/Compiler/GCC/6.4.0-2.28/hwloc/1.11.8', []),
            ]),
        ]
        # Lua module syntax requires Lmod
        if isinstance(self.modtool, Lmod):
            test_cases.append(('HierarchicalMNS', 'Lua', 'all', [
                ('all/Core/GCC/6.4.0-2.28.lua', []),
                ('all/Compiler/GCC/6.4.0-2.28/hwloc/1.11.8.lua', []),
            ]))
        for mns, syntax, suffix, expected_mods in test_cases:
            with self.subTest(mns=mns, syntax=syntax, suffix=suffix):
                os.environ['EASYBUILD_MODULE_NAMING_SCHEME'] = mns
                init_config(args=['--module-syntax=%s' % syntax],
                            build_options={'robot_path': TEST_ECS_DIR, 'suffix_modules_path': suffix})
                ecs, _ = parse_easyconfigs([(hwloc_ec, False)])
                specs = resolve_dependencies(ecs, self.modtool, retain_all_deps=True)
                expected = [{'install_subdir': subdir, 'module_file': mod_file, 'module_symlinks': mod_symlinks}
                            for subdir, (mod_file, mod_symlinks) in zip([gcc_subdir, hwloc_subdir], expected_mods)]
                # dummy entries for dependencies without an easyconfig are skipped
                self.assertEqual(det_installations([{'ec': None}] + specs), expected)

        # easyconfigs with data_sources are not supported (all of them are listed in the error)
        specs = [{'ec': None, 'spec': None}]
        specs.extend({'ec': {'data_sources': ['data.tar.gz']}, 'spec': f'data{i}.eb'} for i in (1, 2))
        error_pattern = r"'data_sources' is not supported \(yet\) with --bwrap:\n\* data1.eb\n\* data2.eb$"
        self.assertRaisesRegex(EasyBuildError, error_pattern, det_installations, specs)

        # updating keeps the order, without duplicates (e.g. for multiple easystack entries)
        foo, bar = {'install_subdir': 'foo/1.0'}, {'install_subdir': 'bar/2.0'}
        with mock.patch.dict(bwrap._bwrap_info, {'installations': []}):
            update_bwrap_info('installations', [foo])
            update_bwrap_info('installations', [foo, bar])
            self.assertEqual(get_bwrap_info('installations'), [foo, bar])

    def test_mark_bwrap_success(self):
        """Test mark_bwrap_success function."""
        bwrap_installpath = os.path.join(self.test_prefix, 'bwrap')
        init_config(build_options={'bwrap_installpath': bwrap_installpath})
        ecs, _ = parse_easyconfigs([(os.path.join(TEST_ECS_DIR, 'g', 'gzip', 'gzip-1.4.eb'), False)])
        marker = os.path.join(bwrap_installpath, 'success', 'gzip', '1.4')

        # only marked in bwrap namespace
        with mock.patch.dict(os.environ):
            os.environ.pop('EB_BWRAP_CMD', None)
            mark_bwrap_success(ecs[0])
        self.assertNotExists(marker)

        with mock.patch.dict(os.environ, {'EB_BWRAP_CMD': 'bwrap'}):
            mark_bwrap_success(ecs[0])
        self.assertExists(marker)

    def test_prepare_bwrap(self):
        """Test prepare_bwrap function."""
        installpath = os.path.realpath(os.path.join(self.test_prefix, 'install'))
        software = os.path.join(installpath, 'software')
        modules = os.path.join(installpath, 'modules')
        bwrap_installpath = os.path.join(self.test_prefix, 'bwrap')
        bwrap_software = os.path.join(bwrap_installpath, 'software')
        bwrap_modules = os.path.join(bwrap_installpath, 'modules')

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
        # symlinked installation directory: mounted on where it points to (bwrap can not mount on a symlink)
        foo_target = os.path.join(self.test_prefix, 'elsewhere', 'foo', '1.0')
        mkdir(foo_target, parents=True)
        mkdir(os.path.join(software, 'foo'), parents=True)
        symlink(foo_target, os.path.join(software, 'foo', '1.0'))
        installations = [
            {'install_subdir': 'foo/1.0', 'module_file': 'all/foo/1.0.lua', 'module_symlinks': ['tools/foo/1.0.lua']},
            {'install_subdir': 'bar/2.0', 'module_file': 'all/bar/2.0.lua', 'module_symlinks': []},
        ]
        set_bwrap_info('installations', installations)
        # success markers of installations to (re)install are removed, others are kept
        for subdir in ['foo/1.0', 'baz/1.0']:
            write_file(os.path.join(bwrap_installpath, 'success', subdir), '')
        with self.mocked_stdout_stderr():
            prepare_bwrap(bwrap_installpath)
        self.assertNotExists(os.path.join(bwrap_installpath, 'success', 'foo', '1.0'))
        self.assertExists(os.path.join(bwrap_installpath, 'success', 'baz', '1.0'))
        expected = [
            'bwrap', '--dev-bind', '/', '/',
            '--bind', os.path.join(bwrap_software, 'foo', '1.0'), os.path.realpath(foo_target),
            '--bind', bwrap_modules, modules,
            '--bind', os.path.join(bwrap_software, 'bar', '2.0'), os.path.join(software, 'bar', '2.0'),
        ]
        self.assertEqual(get_bwrap_info('bwrap_cmd'), expected)
        self.assertEqual(os.environ['EB_BWRAP_CMD'], ' '.join(expected))
        bwrap_info = json.loads(read_file(os.path.join(bwrap_installpath, 'bwrap_info.json')))
        self.assertEqual(bwrap_info['bwrap_cmd'], expected)
        self.assertEqual(bwrap_info['installations'], installations)
        self.assertExists(os.path.join(bwrap_modules, 'all', 'foo', '0.9.lua'))

        # bwrap install path is locked (same lock as for --bwrap-deploy), and lock is released again
        bwrap_lock = os.path.join(os.path.realpath(bwrap_installpath), '.locks', 'bwrap_installpath.lock')
        self.assertEqual(os.listdir(os.path.dirname(bwrap_lock)), [])
        mkdir(bwrap_lock)
        error_pattern = r"Lock .*/bwrap/.locks/bwrap_installpath.lock already exists, aborting!$"
        self.assertRaisesRegex(EasyBuildError, error_pattern, prepare_bwrap, bwrap_installpath)
        remove_dir(bwrap_lock)

        # bwrap_info.json of earlier run that is not deployed yet is never replaced (also not with same installations)
        bwrap_infopath = os.path.join(bwrap_installpath, 'bwrap_info.json')
        bwrap_info_txt = read_file(bwrap_infopath)
        error_pattern = (r"Installations of an earlier --bwrap run in .*/bwrap are not deployed yet: deploy them with "
                         r"--bwrap-deploy, or use another bwrap install path \(--bwrap-installpath\). "
                         r"To discard them instead, wait until that run has finished \(including its jobs\), "
                         r"then remove .*/bwrap/bwrap_info.json$")
        self.assertRaisesRegex(EasyBuildError, error_pattern, prepare_bwrap, bwrap_installpath)
        self.assertEqual(read_file(bwrap_infopath), bwrap_info_txt)
        os.remove(bwrap_infopath)

        # bwrap info is checked before writing it, with same check as when reading it
        set_bwrap_info('installations', [{'install_subdir': 'foo/1.0', 'module_file': 'all/foo/1.0.lua'}])
        error_pattern = r"Unexpected structure of bwrap info:\n\* installations\[0\]: missing 'module_symlinks'$"
        with self.mocked_stdout_stderr():
            self.assertRaisesRegex(EasyBuildError, error_pattern, prepare_bwrap, bwrap_installpath)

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
        self.assertNotExists(os.path.join(bwrap_modules, 'all', 'foo', '0.9.lua'))

    def test_bwrap_job(self):
        """Test --bwrap with --job: bwrap namespace is prepared before submitting jobs."""
        bwrap_installpath = os.path.join(self.test_prefix, 'bwrap')
        toy_ec = os.path.join(TEST_ECS_DIR, 't', 'toy', 'toy-0.0.eb')
        # toy module is available in test environment, so rebuild
        args = ['--experimental', '--bwrap', f'--bwrap-installpath={bwrap_installpath}', '--job', '--rebuild']

        def fake_submit_jobs(*args, **kwargs):
            # jobs are run with bwrap command (see submit_jobs)
            self.assertTrue(get_bwrap_info('bwrap_cmd'))
            # stop here, since EasyBuild continues with building after submitting jobs in testing mode
            raise EasyBuildError("jobs submitted")

        with mock.patch.dict(bwrap._bwrap_info), mock.patch.dict(bwrap._bwrap_config):
            with mock.patch('easybuild.main.submit_jobs', side_effect=fake_submit_jobs):
                with self.mocked_stdout_stderr():
                    self.assertRaisesRegex(EasyBuildError, "jobs submitted", self.eb_main, [toy_ec] + args,
                                           raise_error=True)

        # warning if overlays are used (for read-only install paths)
        with mock.patch.dict(bwrap._bwrap_info, {'bwrap_cmd': ['bwrap', '--bind', '/a', '/b']}):
            with self.mocked_stdout_stderr():
                check_bwrap_jobs()
                self.assertEqual(self.get_stderr(), '')
        with mock.patch.dict(bwrap._bwrap_info, {'bwrap_cmd': ['bwrap', '--overlay', '/a']}):
            with self.mocked_stdout_stderr():
                check_bwrap_jobs()
                self.assertIn("WARNING: Multiple jobs running at the same time", self.get_stderr())

        # jobs would be submitted per easystack entry, so that's not supported
        easystack = os.path.join(self.test_prefix, 'easystack.yml')
        write_file(easystack, f"easyconfigs:\n  - {toy_ec}\n")
        error_pattern = "--job is not supported \\(yet\\) with --bwrap when using an easystack file"
        with self.mocked_stdout_stderr():
            self.assertRaisesRegex(EasyBuildError, error_pattern, self.eb_main, ['--easystack', easystack] + args,
                                   raise_error=True)

    def setup_deploy(self, read_only=False):
        """
        Set up for deploying: old installation of foo/1.0 with its module file, empty installation directory
        for bar/2.0 (mount target for new installation), and bwrap installations of both

        :param read_only: make installation directories of foo/1.0 read-only (--read-only-installdir)
        """
        # install path EasyBuild is configured with (installations are deployed to those)
        self.installpath = os.path.realpath(self.test_installpath)
        self.software = os.path.join(self.installpath, 'software')
        self.modules = os.path.join(self.installpath, 'modules')
        self.bwrap_installpath = os.path.join(self.test_prefix, 'bwrap')
        self.bwrap_software = os.path.join(self.bwrap_installpath, 'software')
        self.bwrap_modules = os.path.join(self.bwrap_installpath, 'modules')
        self.bwrap_infopath = os.path.join(self.bwrap_installpath, 'bwrap_info.json')
        self.foo_installdir = os.path.join(self.software, 'foo', '1.0')
        self.foo_module = os.path.join(self.modules, 'all', 'foo', '1.0.lua')

        # clean up earlier setup (made writable first, removing read-only directories takes a while)
        for path in [self.installpath, self.bwrap_installpath]:
            if os.path.exists(path):
                adjust_permissions(path, stat.S_IWUSR, add=True, recursive=True)
                remove_dir(path)

        write_file(os.path.join(self.foo_installdir, 'old.txt'), 'old')
        write_file(self.foo_module, 'old foo module')
        mkdir(os.path.join(self.software, 'bar', '2.0'), parents=True)
        for subdir in ['foo/1.0', 'bar/2.0']:
            write_file(os.path.join(self.bwrap_software, subdir, 'new.txt'), 'new')
            write_file(os.path.join(self.bwrap_modules, 'all', subdir + '.lua'), f'new {subdir} module')
            # marked as successful by EasyBuild in bwrap namespace
            write_file(os.path.join(self.bwrap_installpath, 'success', subdir), '')
        # symlinks to module files point to the final location
        mkdir(os.path.join(self.bwrap_modules, 'tools', 'foo'), parents=True)
        symlink(self.foo_module, os.path.join(self.bwrap_modules, 'tools', 'foo', '1.0.lua'))
        # existing module that was copied to the bwrap install path, must not be deployed
        write_file(os.path.join(self.bwrap_modules, 'all', 'baz', '1.0.lua'), 'other baz module')
        if read_only:
            for path in [self.foo_installdir, os.path.join(self.bwrap_software, 'foo', '1.0')]:
                os.chmod(path, stat.S_IRUSR | stat.S_IXUSR)

        bwrap_info = {
            'bwrap_cmd': ['bwrap'],
            'bwrap_eb_options': ['--disable-bwrap'],
            'bwrap_installpath': self.bwrap_installpath,
            'installpath_software': self.software,
            'installpath_modules': self.modules,
            'bwrap_installpath_software': self.bwrap_software,
            'bwrap_installpath_modules': self.bwrap_modules,
            # foo/1.0 is a dependency of bar/2.0, so it is deployed first
            'installations': [
                {'install_subdir': 'foo/1.0', 'module_file': 'all/foo/1.0.lua',
                 'module_symlinks': ['tools/foo/1.0.lua']},
                {'install_subdir': 'bar/2.0', 'module_file': 'all/bar/2.0.lua', 'module_symlinks': []},
            ],
        }
        write_file(self.bwrap_infopath, json.dumps(bwrap_info))

    def deploy(self, **kwargs):
        """Deploy (with mocked output), return stderr"""
        with self.mocked_stdout_stderr():
            deploy_bwrap(self.bwrap_installpath, **kwargs)
            return self.get_stderr()

    def assert_deploy_fails(self, error_pattern, **kwargs):
        """Check that deploying fails with specified error"""
        with self.mocked_stdout_stderr():
            self.assertRaisesRegex(EasyBuildError, error_pattern, deploy_bwrap, self.bwrap_installpath, **kwargs)

    def check_deployed(self):
        """Check that bwrap installations have been deployed (without leftovers)"""
        self.assertEqual(os.listdir(self.foo_installdir), ['new.txt'])
        self.assertEqual(os.listdir(os.path.join(self.software, 'foo')), ['1.0'])
        self.assertEqual(os.listdir(os.path.join(self.software, 'bar')), ['2.0'])
        self.assertEqual(read_file(self.foo_module), 'new foo/1.0 module')
        self.assertEqual(os.listdir(os.path.join(self.modules, 'all', 'foo')), ['1.0.lua'])
        self.assertEqual(read_file(os.path.join(self.modules, 'all', 'bar', '2.0.lua')), 'new bar/2.0 module')
        self.assertEqual(os.readlink(os.path.join(self.modules, 'tools', 'foo', '1.0.lua')), self.foo_module)
        self.assertNotExists(os.path.join(self.modules, 'all', 'baz'))
        self.assertNotExists(self.bwrap_infopath)

    def test_deploy_bwrap_cleanup(self):
        """Test cleaning up bwrap install path after deploying."""
        # read-only installation directories (--read-only-installdir)
        self.setup_deploy(read_only=True)
        # overlayfs creates work directories without any permissions
        work_dir = os.path.join(self.bwrap_installpath, 'workdir', 'modules', 'work')
        mkdir(work_dir, parents=True)
        os.chmod(work_dir, 0)
        # files not created by --bwrap are kept
        write_file(os.path.join(self.bwrap_installpath, 'other.txt'), 'other')

        self.assertEqual(self.deploy(cleanup=True), '')
        self.check_deployed()
        self.assertEqual(sorted(os.listdir(self.bwrap_installpath)), ['.locks', 'other.txt'])

    def test_deploy_bwrap_checks(self):
        """Test checks done by deploy_bwrap before deploying anything."""
        self.setup_deploy()

        error_pattern = "Unknown deploy method 'foo', should be one of: swap, rsync"
        self.assert_deploy_fails(error_pattern, method='foo')
        with mock.patch.dict(os.environ, {'PATH': ''}):
            self.assert_deploy_fails("Command 'rsync' not found", method='rsync')
        self.assertEqual(os.listdir(os.path.join(self.software, 'foo')), ['1.0'])

        # installations must have been built for the install paths EasyBuild is configured with
        init_config(args=[f"--installpath-modules={os.path.join(self.test_prefix, 'other')}"])
        error_pattern = (r"were built for other install paths than EasyBuild is configured with:\n"
                         r"\* modules install path: .*/modules \(built for\) vs .*/other \(configured\)$")
        self.assert_deploy_fails(error_pattern)
        init_config()

        # bwrap_info.json must be valid JSON
        bwrap_info = json.loads(read_file(self.bwrap_infopath))
        write_file(self.bwrap_infopath, '{')
        self.assert_deploy_fails(r"Failed to read .*/bwrap_info.json: Expecting property name")

        # structure of bwrap_info.json must be as expected
        bwrap_info['installations'][0]['module_symlinks'] = 'tools/foo/1.0.lua'
        write_file(self.bwrap_infopath, json.dumps(bwrap_info))
        error_pattern = r"Unexpected structure of .*:\n\* installations\[0\]: 'module_symlinks' should be a list$"
        self.assert_deploy_fails(error_pattern)

        # paths of installations and module files must stay within the install paths
        self.setup_deploy()
        bwrap_info = json.loads(read_file(self.bwrap_infopath))
        bwrap_info['installations'][0]['install_subdir'] = '../foo/1.0'
        bwrap_info['installations'][1]['module_symlinks'] = ['/tmp/bar/2.0.lua']
        write_file(self.bwrap_infopath, json.dumps(bwrap_info))
        error_pattern = r"Invalid paths in .* \(must be relative, without '..'\): \.\./foo/1.0, /tmp/bar/2.0.lua$"
        self.assert_deploy_fails(error_pattern)

        # all problems are listed, nothing is deployed
        self.setup_deploy()
        remove_dir(os.path.join(self.bwrap_software, 'foo', '1.0'))
        os.remove(os.path.join(self.bwrap_installpath, 'success', 'bar', '2.0'))
        os.remove(os.path.join(self.bwrap_modules, 'tools', 'foo', '1.0.lua'))
        error_pattern = (r"Not deploying installations from .*\n"
                         r"\* foo/1.0: installation directory .*/bwrap/software/foo/1.0 not found\n"
                         r"\* bar/2.0: installation not completed successfully \(not marked as successful in "
                         r".*/bwrap/success\)\n"
                         r"\* tools/foo/1.0.lua: module file not found in")
        self.assert_deploy_fails(error_pattern)
        self.assertEqual(os.listdir(self.foo_installdir), ['old.txt'])
        self.assertEqual(read_file(self.foo_module), 'old foo module')

        # whiteouts (deleted files) are only searched for if overlays were used
        def fake_find_overlay_whiteouts(path):
            return [os.path.join(path, 'removed.txt')]

        self.setup_deploy()
        with mock.patch.object(bwrap, 'find_overlay_whiteouts', side_effect=fake_find_overlay_whiteouts) as fake:
            self.deploy()
            fake.assert_not_called()

            self.setup_deploy()
            bwrap_info = json.loads(read_file(self.bwrap_infopath))
            bwrap_info['bwrap_cmd'].append('--overlay')
            write_file(self.bwrap_infopath, json.dumps(bwrap_info))
            error_pattern = r"\* bar/2.0: deleting files is not supported \(overlay whiteouts found: .*/removed.txt\)"
            self.assert_deploy_fails(error_pattern)

    def test_deploy_bwrap(self):
        """Test deploy_bwrap function."""
        # removed directories, with foo module file at that time
        removed = []
        orig_remove_dir = bwrap.remove_dir

        def fake_remove_dir(path):
            removed.append((path, read_file(self.foo_module)))
            orig_remove_dir(path)

        for method in ['swap', 'rsync']:
            with self.subTest(method=method):
                # read-only installation directories (--read-only-installdir) are supported
                self.setup_deploy(read_only=True)
                foo_inode = os.stat(self.foo_installdir).st_ino

                removed.clear()
                with mock.patch.object(bwrap, 'remove_dir', side_effect=fake_remove_dir):
                    stderr = self.deploy(method=method)
                self.assertEqual(stderr, '')
                self.check_deployed()
                # old installation (swap) or copy (rsync) is only removed once the module files are in place
                superseded = os.path.join(self.software, 'foo', '.1.0.eb-bwrap-old' if method == 'swap' else
                                          '.1.0.eb-bwrap-new')
                self.assertIn((superseded, 'new foo/1.0 module'), removed)
                # rsync replaces files one by one, so the installation directory is not replaced
                self.assertEqual(os.stat(self.foo_installdir).st_ino == foo_inode, method == 'rsync')
                # installations are copied, so bwrap installation directories are kept
                self.assertExists(os.path.join(self.bwrap_software, 'foo', '1.0', 'new.txt'))

        # same installations can not be deployed twice
        self.assert_deploy_fails("No bwrap_info.json found")

        # symlinked installation directory: deployed to where it points to, symlink is kept
        for method in ['swap', 'rsync']:
            with self.subTest(method=method):
                self.setup_deploy()
                target = os.path.join(self.test_prefix, 'elsewhere', 'foo', '1.0')
                remove_dir(os.path.dirname(target))
                mkdir(os.path.dirname(target), parents=True)
                os.rename(self.foo_installdir, target)
                symlink(target, self.foo_installdir)
                self.deploy(method=method)
                self.check_deployed()
                self.assertEqual(os.readlink(self.foo_installdir), target)
                self.assertEqual(os.listdir(os.path.dirname(target)), ['1.0'])

    def test_deploy_bwrap_failures(self):
        """Test deploy_bwrap when deploying fails: what was deployed is reported, deploying again completes it"""
        overview_none = (r"was not completed:\n"
                         r"\* installations deployed: \(none\)\n"
                         r"\* installations not \(completely\) deployed: foo/1.0, bar/2.0\n"
                         r"\* module files deployed: \(none\)\n"
                         r"\* module files not deployed: all/foo/1.0.lua, tools/foo/1.0.lua, all/bar/2.0.lua\n"
                         r"Once the cause of the problem is fixed, run EasyBuild with --bwrap-deploy again "
                         r"to complete it")
        overview_foo = (r"was not completed:\n"
                        r"\* installations deployed: foo/1.0\n"
                        r"\* installations not \(completely\) deployed: bar/2.0\n"
                        r"\* module files deployed: all/foo/1.0.lua, tools/foo/1.0.lua\n"
                        r"\* module files not deployed: all/bar/2.0.lua\n")
        orig_replace = os.replace

        def fake_replace(fail_srcs, exc):
            """Fake failure of renaming paths ending with one of the specified suffixes"""
            def replace(src, dst):
                if any(src.endswith(x) for x in fail_srcs):
                    # new exception each time (raising the same one twice creates a cycle of exceptions)
                    raise exc()
                orig_replace(src, dst)
            return replace

        def eacces():
            return OSError(errno.EACCES, os.strerror(errno.EACCES))

        # failing swap of foo/1.0: old installation is put back, or error mentions where both installations are
        for fail_restore, error_pattern in [
            (False, r"Failed to rename .*/foo/.1.0.eb-bwrap-new .*\(old installation was put back\)\n"),
            (True, r"; Failed to rename old installation .*/foo/.1.0.eb-bwrap-old to .*; "
                   r"new installation is in .*/foo/.1.0.eb-bwrap-new, "
                   r"old installation is in .*/foo/.1.0.eb-bwrap-old\n"),
        ]:
            self.setup_deploy()
            fail_srcs = ['foo/.1.0.eb-bwrap-new'] + (['foo/.1.0.eb-bwrap-old'] if fail_restore else [])
            with mock.patch('os.replace', side_effect=fake_replace(fail_srcs, eacces)):
                self.assert_deploy_fails(error_pattern + r"Deploying installations .* " + overview_none)
            if not fail_restore:
                self.assertEqual(os.listdir(self.foo_installdir), ['old.txt'])
            self.deploy()
            self.check_deployed()

        # installations are deployed one by one, each together with its module files, in dependency order:
        # if replacing bar/2.0 fails, foo/1.0 is completely deployed, and copy of module file of bar/2.0 is removed
        self.setup_deploy()
        with mock.patch('os.replace', side_effect=fake_replace(['bar/.2.0.eb-bwrap-new'], eacces)):
            self.assert_deploy_fails(overview_foo)
        self.assertEqual(read_file(self.foo_module), 'new foo/1.0 module')
        self.assertEqual(os.listdir(os.path.join(self.modules, 'all', 'bar')), [])
        self.deploy()
        self.check_deployed()

        # when interrupted (Ctrl-C), what was deployed is reported too, and it remains an interruption
        self.setup_deploy()
        with mock.patch('os.replace', side_effect=fake_replace(['bar/.2.0.eb-bwrap-new'], KeyboardInterrupt)):
            with self.mocked_stdout_stderr():
                self.assertRaises(KeyboardInterrupt, deploy_bwrap, self.bwrap_installpath)
                stderr = self.get_stderr()
        self.assertRegex(stderr, r"WARNING: Deploying installations from .* " + overview_foo)
        self.deploy()
        self.check_deployed()

        # bwrap install path is locked while deploying (same lock as for --bwrap), so it can not be changed meanwhile
        self.setup_deploy()
        bwrap_lock = os.path.join(os.path.realpath(self.bwrap_installpath), '.locks', 'bwrap_installpath.lock')
        mkdir(bwrap_lock, parents=True)
        self.assert_deploy_fails(r"Lock .*/bwrap/.locks/bwrap_installpath.lock already exists, aborting!$")
        self.assertEqual(os.listdir(self.foo_installdir), ['old.txt'])

        # installations are locked while deploying them, with same lock as for building them:
        # existing lock for bar/2.0 stops deploying it, lock for foo/1.0 is removed again
        self.setup_deploy()
        bar_lock = det_lock_path(os.path.join(install_path(typ='software'), 'bar', '2.0').replace('/', '_'))
        mkdir(bar_lock, parents=True)
        self.assert_deploy_fails(r"Lock .*_bar_2.0.lock already exists, aborting!\n.*" + overview_foo)
        self.assertEqual(os.listdir(os.path.dirname(bar_lock)), [os.path.basename(bar_lock)])
        remove_dir(bar_lock)
        self.deploy()
        self.check_deployed()
        # all locks are removed again
        self.assertEqual(os.listdir(os.path.dirname(bar_lock)), [])
        self.assertEqual(os.listdir(os.path.dirname(bwrap_lock)), [])

        # if copying bar/2.0 fails, the (partial) copy is removed, and old bar/2.0 is left untouched
        self.setup_deploy()
        orig_copy_dir = bwrap.copy_dir

        def fake_copy_dir(path, target_path, **kwargs):
            orig_copy_dir(path, target_path, **kwargs)
            if target_path.endswith('bar/.2.0.eb-bwrap-new'):
                raise EasyBuildError("No space left on device")

        with mock.patch.object(bwrap, 'copy_dir', side_effect=fake_copy_dir):
            self.assert_deploy_fails(r"No space left on device\n.*" + overview_foo)
        self.assertEqual(os.listdir(os.path.join(self.software, 'bar')), ['2.0'])
        self.assertEqual(os.listdir(os.path.join(self.software, 'bar', '2.0')), [])
        self.assertNotExists(os.path.join(self.modules, 'all', 'bar'))
        self.deploy()
        self.check_deployed()

        # if copying module file of bar/2.0 fails, the (partial) copy is removed, and the copy of bar/2.0 too
        self.setup_deploy()

        def fake_copy_file(path, target_path, **kwargs):
            if target_path.endswith('bar/.2.0.lua.eb-bwrap-new~'):
                write_file(target_path, 'partial')
                raise EasyBuildError("No space left on device")
            orig_copy_file(path, target_path, **kwargs)

        # lock is only released after cleanup, so another deploy can not stage files that are then removed
        bar_dirs_when_unlocked = []

        def fake_remove_lock(name):
            if name.endswith('_bar_2.0'):
                bar_dirs_when_unlocked.append([os.listdir(os.path.join(self.modules, 'all', 'bar')),
                                               os.listdir(os.path.join(self.software, 'bar'))])
            orig_remove_lock(name)

        orig_copy_file, orig_remove_lock = bwrap.copy_file, bwrap.remove_lock
        with mock.patch.object(bwrap, 'copy_file', side_effect=fake_copy_file), \
                mock.patch.object(bwrap, 'remove_lock', side_effect=fake_remove_lock):
            self.assert_deploy_fails(r"No space left on device\n.*" + overview_foo)
        self.assertEqual(bar_dirs_when_unlocked, [[[], ['2.0']]])
        self.deploy()
        self.check_deployed()

        # if rsync fails, it is reported like EasyBuild does for builds (with path to file with full output)
        self.setup_deploy()
        rsync = os.path.join(self.test_prefix, 'fake_rsync', 'rsync')
        write_file(rsync, "#!/bin/bash\necho 'rsync error: some files could not be transferred'\nexit 23\n")
        os.chmod(rsync, stat.S_IRWXU)
        with mock.patch.dict(os.environ, {'PATH': f"{os.path.dirname(rsync)}:{os.environ['PATH']}"}):
            error_pattern = (r"Failed to update .*/foo/1.0 with rsync \(old and new files may be mixed, "
                             r"new installation directory .*/foo/.1.0.eb-bwrap-new is kept\)\n"
                             r"Deploying installations from")
            with self.mocked_stdout_stderr():
                self.assertRaisesRegex(EasyBuildError, error_pattern, deploy_bwrap, self.bwrap_installpath,
                                       method='rsync')
                stderr = self.get_stderr()
        self.assertIn("ERROR: Shell command failed!", stderr)
        self.deploy()
        self.check_deployed()

    def test_deploy_bwrap_leftovers(self):
        """Test deploy_bwrap with leftovers of an earlier (interrupted) deploy."""
        new_dir = os.path.join('foo', '.1.0.eb-bwrap-new')
        old_dir = os.path.join('foo', '.1.0.eb-bwrap-old')
        # - (read-only) copy of new installation: removed
        # - old installation while installation directory exists (interrupted after replacing it): removed first
        # - old installation while installation directory does not exist (interrupted while replacing it):
        #   only removed once the new installation is in place
        for leftover, installdir_exists in [(new_dir, True), (old_dir, True), (old_dir, False)]:
            self.setup_deploy()
            leftover = os.path.join(self.software, leftover)
            if installdir_exists:
                write_file(os.path.join(leftover, 'leftover.txt'), 'leftover')
                os.chmod(leftover, stat.S_IRUSR | stat.S_IXUSR)
            else:
                os.rename(self.foo_installdir, leftover)
            # also leftover copy of module file
            write_file(os.path.join(self.modules, 'all', 'foo', '.1.0.lua.eb-bwrap-new~'), 'leftover')
            self.deploy()
            self.check_deployed()

    def test_deploy_bwrap_dry_run(self):
        """Test deploy_bwrap with --extended-dry-run: nothing is changed, but what would be done is printed."""
        def get_state():
            """Get all paths (with permissions) in install path and bwrap install path"""
            state = []
            for path in [self.installpath, self.bwrap_installpath]:
                for dirpath, dirnames, filenames in os.walk(path):
                    for name in dirnames + filenames:
                        entry = os.path.join(dirpath, name)
                        state.append((entry, os.lstat(entry).st_mode))
            return sorted(state)

        for method in ['swap', 'rsync']:
            with self.subTest(method=method):
                # read-only, so rsync method has to make installation directory writable
                self.setup_deploy(read_only=True)
                # leftover that would be removed (not printed in the test environment, which is silent)
                write_file(os.path.join(self.software, 'foo', '.1.0.eb-bwrap-new', 'leftover.txt'), 'leftover')
                state = get_state()
                args = ['--experimental', '--bwrap-deploy', f'--bwrap-installpath={self.bwrap_installpath}',
                        '--extended-dry-run', f'--bwrap-deploy-method={method}', '--trace',
                        '--cleanup-bwrap-installpath']
                with self.mocked_stdout_stderr():
                    self.eb_main(args, raise_error=True)
                    stdout = self.get_stdout()
                self.assertEqual(get_state(), state)

                new_dir = os.path.join(self.software, 'foo', '.1.0.eb-bwrap-new')
                new_symlink = os.path.join(self.modules, 'tools', 'foo', '.1.0.lua.eb-bwrap-new~')
                expected = [
                    f"== deploying installations from {self.bwrap_installpath} [DRY RUN]\n",
                    # line per installation, each trace message followed by what would be done
                    f"== deploying foo/1.0 [DRY RUN]\n"
                    f"  >> copying installation foo/1.0 next to {self.foo_installdir}\n"
                    f"copied directory {os.path.join(self.bwrap_software, 'foo', '1.0')} to {new_dir}",
                    f"  >> copying module file all/foo/1.0.lua next to {self.foo_module}\n"
                    f"copied file {os.path.join(self.bwrap_modules, 'all', 'foo', '1.0.lua')} to ",
                    "== deploying bar/2.0 [DRY RUN]\n",
                    f"  >> putting installation in place: bar/2.0 -> {os.path.join(self.software, 'bar', '2.0')}\n",
                    f"  >> putting module file in place: tools/foo/1.0.lua -> "
                    f"{os.path.join(self.modules, 'tools', 'foo', '1.0.lua')}\n"
                    f"renamed new module file {new_symlink} to ",
                    f"created symlink {new_symlink} to {self.foo_module}",
                    "dry run, so 2 installation(s) with their module files were not deployed",
                ]
                if method == 'swap':
                    expected.append(f"renamed old installation {self.foo_installdir} to ")
                else:
                    # rsync command is not printed in the test environment (which is silent)
                    expected.append(f"made directories in {self.foo_installdir} writable")
                for line in expected:
                    self.assertIn(line, stdout)
                self.assertNotIn("log file:", stdout)

        # with --dry-run, only installations and module files that would be deployed are listed
        self.setup_deploy()
        state = get_state()
        args = ['--experimental', '--bwrap-deploy', f'--bwrap-installpath={self.bwrap_installpath}', '--dry-run']
        with self.mocked_stdout_stderr():
            self.eb_main(args, raise_error=True)
            stdout = self.get_stdout()
        self.assertEqual(get_state(), state)
        expected = (f"== deploying installations from {self.bwrap_installpath} [DRY RUN]\n"
                    "installations that would be deployed, with their module files:\n"
                    "* foo/1.0 (all/foo/1.0.lua, tools/foo/1.0.lua)\n"
                    "* bar/2.0 (all/bar/2.0.lua)\n")
        self.assertTrue(stdout.startswith(expected), stdout)

    def test_deploy_bwrap_option(self):
        """Test --bwrap-deploy option."""
        self.setup_deploy()
        args = ['--experimental', '--bwrap-deploy', f'--bwrap-installpath={self.bwrap_installpath}',
                '--cleanup-bwrap-installpath']
        error_pattern = "--bwrap and --bwrap-deploy can not be used together"
        self.assertRaisesRegex(EasyBuildError, error_pattern, self.eb_main, args + ['--bwrap'], raise_error=True)
        with mock.patch.dict(os.environ, {'EB_BWRAP_CMD': 'bwrap'}):
            error_pattern = r"--bwrap-deploy can not be used in a bwrap namespace"
            self.assertRaisesRegex(EasyBuildError, error_pattern, self.eb_main, args, raise_error=True)

        with self.mocked_stdout_stderr():
            self.eb_main(args, raise_error=True)
            stdout = self.get_stdout()
        self.check_deployed()
        self.assertIn(f"== deploying installations from {self.bwrap_installpath}\n", stdout)

        # log file is copied to bwrap install path
        log_files = glob.glob(os.path.join(self.bwrap_installpath, 'easybuild-deploy-*.log'))
        self.assertEqual(len(log_files), 1)
        self.assertIn("deployed 2 installation(s) with their module files", read_file(log_files[0]))
        self.assertIn(f"== log file: {log_files[0]}", stdout)

        # bwrap install path is cleaned up (--cleanup-bwrap-installpath)
        self.assertEqual(sorted(os.listdir(self.bwrap_installpath)), ['.locks', os.path.basename(log_files[0])])
        self.assertIn(f"== cleaned up bwrap install path {self.bwrap_installpath}", stdout)


def suite(loader=None):
    """ returns all the testcases in this module """
    if loader:
        return loader.loadTestsFromTestCase(BwrapTest)
    else:
        return TestLoaderFiltered().loadTestsFromTestCase(BwrapTest, sys.argv[1:])


if __name__ == '__main__':
    res = TextTestRunner(verbosity=1).run(suite())
    sys.exit(len(res.failures))
