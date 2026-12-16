##
# Copyright 2013-2025 Ghent University
#
# This file is triple-licensed under GPLv2 (see below), MIT, and
# BSD three-clause licenses.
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
EasyBuild support for ROCm Clang + Flang compiler toolchain.

Authors:

* Jan Reuter (jan@zyten.de)
* Kenneth Hoste (HPC-UGent)
"""
import os
import re

from easybuild.tools.build_log import EasyBuildError
from easybuild.tools.environment import setvar
from easybuild.tools.filetools import copy_file, read_file, write_file, which
from easybuild.tools.toolchain.toolchain import SYSTEM_TOOLCHAIN_NAME
from easybuild.toolchains.compiler.llvm_compilers import LLVMCompilers

TC_CONSTANT_ROCM = "ROCm"


class ROCmCompilers(LLVMCompilers):
    """Compiler toolchain with ROCm compilers (amdclang/amdclang++/amdflang)."""
    COMPILER_FAMILY = TC_CONSTANT_ROCM
    SUBTOOLCHAIN = SYSTEM_TOOLCHAIN_NAME

    COMPILER_CC = 'amdclang'
    COMPILER_CXX = 'amdclang++'

    COMPILER_F77 = 'amdflang'
    COMPILER_F90 = 'amdflang'
    COMPILER_FC = 'amdflang'

    def prepare_rpath_wrappers(self, *args, **kwargs):
        """
        Put RPATH wrapper scripts in place for compiler and linker commands

        Also do this for clang/clang++/flang commands, next to ROCm compiler commands (amdclang/amdclang++/amdflang)
        """
        super().prepare_rpath_wrappers(*args, **kwargs)

        amd_prefix = 'amd'
        compiler_cmds = [self.COMPILER_CC, self.COMPILER_CXX, self.COMPILER_F77, self.COMPILER_F90, self.COMPILER_FC]
        for compiler_cmd in [c for c in compiler_cmds if c.startswith(amd_prefix)]:
            wrapper = which(compiler_cmd)

            if not wrapper:
                raise EasyBuildError(f"{compiler_cmd} command not found!")
            elif not self.is_rpath_wrapper(wrapper):
                raise EasyBuildError(f"{wrapper} is not an RPATH compiler wrapper for {compiler_cmd}")
            else:
                parent_dir = os.path.dirname(wrapper)
                new_compiler_cmd = compiler_cmd[len(amd_prefix):]
                new_wrapper = os.path.join(parent_dir, new_compiler_cmd)
                copy_file(wrapper, new_wrapper)

                new_wrapper_txt = read_file(new_wrapper)
                regex = re.compile(re.escape(compiler_cmd), re.M)
                new_wrapper_txt = regex.sub(new_compiler_cmd, new_wrapper_txt)
                write_file(new_wrapper, new_wrapper_txt)
                self.log.info(f"Extra RPATH compiler wrapper created for {new_compiler_cmd}")

        # The HIP module sets $HIP_CLANG_PATH to the bin directory of the real ROCm-LLVM installation. Both hipcc and
        # hipconfig use this (if it is set) to find the compiler. The result is that these find the real compiler, not
        # the compiler wrapper. Thus build systems (e.g. CMake's CMakeDeteremineHIPCompiler.cmake) that rely on hipcc/
        # hipconfig to find the compiler will bypass the wrapper and the build won't contain RPATHs.
        # To resolve this, we set the HIP_CLANG_PATH to the compiler wrappers. We do this conditionally, only if 
        # HIP_CLANG_PATH was set, to avoid introducing HIP-related variables in a build environment that has nothing 
        # to do with HIP (otherwise, build systems might erroneously enable HIP support)
        # Original issue: https://github.com/easybuilders/easybuild-easyconfigs/pull/25637#issuecomment-4236606787
        if os.getenv('HIP_CLANG_PATH'):
            cxx_wrapper = which(self.COMPILER_CXX)
            wrappers_dir = os.path.dirname(cxx_wrapper)
            self.log.info(f"Setting $HIP_CLANG_PATH to {wrappers_dir} (was: {os.getenv('HIP_CLANG_PATH')})")
            setvar('HIP_CLANG_PATH', wrappers_dir)
