"""Preserve each interpreter's frozen Windows classification without warnings."""
from pathlib import PureWindowsPath
import warnings

import pytest

from axis_evo.path_compat import windows_component_is_reserved

VALUES = ['', '.', '..', 'normal.txt', '配置.json', '😀.txt', ' a.txt', 'a b.txt',
          'a..b', 'name.', 'name ', '.. ', '..  ', 'file:stream', 'file::$DATA',
          'a*b', 'a?b', 'a"b', 'a<b', 'a>b', 'a|b', '\x00', '\x1f',
          'COM0', 'COM10', 'LPT10', 'COM⁴', 'ＣＯＮ', 'nulx', 'C:', 'C:\\NUL',
          '//host/share/NUL', '\\\\?\\C:\\NUL', 'a/NUL.txt', 'a\\CON', 'normal/child.txt']
VALUES += [name + suffix for name in ['CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$',
    *['COM' + str(i) for i in range(1, 10)], *['LPT' + str(i) for i in range(1, 10)],
    'COM¹', 'COM²', 'COM³'] for suffix in ['', '.txt', ' .txt', ':stream']]


@pytest.mark.parametrize('value', VALUES)
def test_component_classification_matches_the_original_current_python(value):
    with warnings.catch_warnings(record=True):
        warnings.simplefilter('always', DeprecationWarning)
        expected = PureWindowsPath(value).is_reserved()
    with warnings.catch_warnings():
        warnings.simplefilter('error', DeprecationWarning)
        assert windows_component_is_reserved(value) == expected


def test_production_planner_and_resolver_do_not_emit_reserved_path_deprecation(tmp_path):
    from axis_evo.skill_planner import _static_path
    from axis_evo.sandbox import Sandbox
    sandbox = Sandbox(tmp_path)
    with warnings.catch_warnings():
        warnings.simplefilter('error', DeprecationWarning)
        _static_path('normal.txt')
        assert sandbox.resolver.resolve('normal.txt') == tmp_path / 'normal.txt'
        with pytest.raises(ValueError):
            _static_path('NUL.txt')
