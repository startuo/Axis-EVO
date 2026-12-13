"""Minimal environment for product workers, including Windows OS paths."""
import os
from pathlib import Path

from axis_evo.process_limits import child_environment as core_child_environment


def child_environment():
    environment = core_child_environment()
    if os.name == 'nt':
        # Some launcher environments provide only SystemRoot. Path consumers
        # must not fall back to literal, unexpanded Windows variables.
        environment.setdefault('WINDIR', environment['SYSTEMROOT'])
        # Core derives SYSTEMDRIVE from the validated local SYSTEMROOT.
        # A redirected ProgramData is valid only as an expanded absolute path.
        program_data = os.environ.get('PROGRAMDATA', '')
        if '%' in program_data or not Path(program_data).is_absolute():
            program_data = environment['SYSTEMDRIVE'] + r'\ProgramData'
        environment['PROGRAMDATA'] = program_data
    return environment
