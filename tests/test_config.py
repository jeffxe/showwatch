import copy
from datetime import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from showwatch.config import Config, load_config

ROOT = Path(__file__).resolve().parents[1]


def test_example_config_loads():
    cfg = load_config(ROOT / "config.example.yaml")
    assert cfg.city == "coimbatore"
    assert cfg.payment.auto_select_payment is False


def test_kill_switch_defaults_off(cfg):
    assert cfg.payment.auto_select_payment is False


def test_normalisation(cfg):
    assert cfg.city == "coimbatore"
    assert cfg.seats.preferred_rows == ["H", "J"]
    assert cfg.max_total_price == pytest.approx(720.0)  # 300*2*1.2


@pytest.mark.parametrize("interval", [0, 30, 59])
def test_poll_interval_minimum(base_cfg_dict, interval):
    d = copy.deepcopy(base_cfg_dict)
    d["polling"]["interval_seconds"] = interval
    with pytest.raises(ValidationError):
        Config.model_validate(d)


@pytest.mark.parametrize("label", ["4111 1111 1111 1111", "4111-1111-1111-1111", "someone@okhdfc"])
def test_payment_label_rejects_credentials(base_cfg_dict, label):
    d = copy.deepcopy(base_cfg_dict)
    d["payment"]["method_label"] = label
    with pytest.raises(ValidationError):
        Config.model_validate(d)


@pytest.mark.parametrize("label", ["UPI", "Saved card ending 1234", "BookMyShow wallet"])
def test_payment_label_accepts_labels(base_cfg_dict, label):
    d = copy.deepcopy(base_cfg_dict)
    d["payment"]["method_label"] = label
    assert Config.model_validate(d).payment.method_label == label


def test_unknown_keys_rejected(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["payment"]["upi_pin"] = "1234"
    with pytest.raises(ValidationError):
        Config.model_validate(d)


def test_time_window_order(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["time_window"] = {"start": "22:00", "end": "18:00"}
    with pytest.raises(ValidationError):
        Config.model_validate(d)


def test_total_cap_consistency(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["max_total_price"] = 500  # < 300*2
    with pytest.raises(ValidationError):
        Config.model_validate(d)


def test_active_hours_cross_midnight(base_cfg_dict):
    d = copy.deepcopy(base_cfg_dict)
    d["polling"]["active_hours"] = {"start": "22:00", "end": "02:00"}
    ah = Config.model_validate(d).polling.active_hours
    assert ah.contains(time(23, 0)) and ah.contains(time(1, 0)) and not ah.contains(time(12, 0))
