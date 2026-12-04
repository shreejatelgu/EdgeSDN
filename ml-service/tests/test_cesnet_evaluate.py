import numpy as np
import pytest
import sys

from cesnet_evaluate import holm, main, mean_ci


def test_mean_ci_known_values_uses_t_distribution():
    result = mean_ci([1, 2, 3])
    assert result["mean"] == 2
    assert result["std"] == 1
    assert result["n"] == 3
    assert result["ci95_low"] == pytest.approx(-0.4841377, abs=1e-6)
    assert result["ci95_high"] == pytest.approx(4.4841377, abs=1e-6)


def test_holm_correction_known_values():
    assert holm([.01, .04, .03]) == pytest.approx([.03, .06, .06])


def test_mean_ci_empty_marks_not_run_values_as_null():
    result = mean_ci([])
    assert result == {"mean": None, "std": None, "ci95_low": None, "ci95_high": None, "n": 0}


def test_missing_run_prints_not_run_and_exits_nonzero(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["cesnet_evaluate.py", "--run-dir", str(tmp_path / "empty")])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "not run" in capsys.readouterr().out
