##
# Copyright 2015-2026 Bart Oldeman
#
# This file is triple-licensed under GPLv2 (see below), MIT, and
# BSD three-clause licenses.
#
# This file is part of EasyBuild,
# originally created by the HPC team of Ghent University (http://ugent.be/hpc/en),
# with support of Ghent University (http://ugent.be/hpc),
# the Flemish Supercomputer Centre (VSC) (https://www.vscentrum.be),
# the Hercules foundation (http://www.herculesstichting.be/in_English)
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
EasyBuild support for NVHPC compiler toolchain.

Authors:

* Bart Oldeman (McGill University, Calcul Quebec, Compute Canada)
* Andreas Herten (Forschungszentrum Juelich)
"""

import os

from easybuild.toolchains.compiler.cuda import Cuda
from easybuild.toolchains.compiler.nvidia_compilers import NvidiaCompilers
from easybuild.toolchains.gcccore import GCCcore
from easybuild.tools.toolchain.toolchain import SYSTEM_TOOLCHAIN_NAME


class NvidiaCompilersToolchain(NvidiaCompilers, Cuda):
    """Simple toolchain with just the NVIDIA HPC SDK compilers."""
    NAME = 'nvidia-compilers'
    # use GCCcore as subtoolchain rather than GCC, since two 'real' compiler-only toolchains don't mix well,
    # in particular in a hierarchical module naming scheme
    SUBTOOLCHAIN = [GCCcore.NAME, SYSTEM_TOOLCHAIN_NAME]
    # nvidia-compilers is only an optional subtoolchain because of legacy reasons;
    # recent NVHPC toolchains (versions >= 25.0) always have nvidia-compilers are subtoolchain
    OPTIONAL = True
    # don't add CUDA runtime libraries to $LIBS
    LIB_CUDA_RUNTIME = None

    def _get_software_root(self, name, required=True):
        """Get install prefix for specified software name; special treatment for CUDA bundled with nvidia-compilers."""
        if name == self.COMPILER_CUDA_MODULE_NAME[0]:
            # $CUDA_ROOT is set by nvidia-compilers module when bundled CUDA is used
            return super()._get_software_root(name, required=False) or os.getenv('CUDA_ROOT')
        else:
            return super()._get_software_root(name, required=required)

    def _get_cuda_compute_capabilities(self):
        """Get list of CUDA compute capabilities to use, with default set by nvidia-compilers module as fallback."""
        cuda_cc = super()._get_cuda_compute_capabilities()
        if not cuda_cc and os.getenv('EBNVHPCCUDACC'):
            # only copied to easyconfig parameter after toolchain is prepared, see prepare_step in EasyBlock
            cuda_cc = os.getenv('EBNVHPCCUDACC').split(',')
        return cuda_cc

    def is_required(self, name):
        """
        Easyconfig nvidia-compilers with bundled CUDA does not need to load the CUDA module.
        """
        if name == self.COMPILER_CUDA_MODULE_NAME[0]:
            return False
        else:
            return super().is_required(name)
