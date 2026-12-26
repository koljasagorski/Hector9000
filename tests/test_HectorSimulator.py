import threading

from Hector9000.HectorSimulator import HectorSimulator as Hector
from Hector9000.conf import HectorConfig as config

hector = Hector(config.config)


def test_scale_readout():
    scale = hector.scale_readout()
    assert scale == 0


def test_Scale_Tare():
    tar = hector.scale_tare()
    assert tar == 0


def test_Pump():
    pump = hector.pump_start()
    assert pump == 1
    pump = hector.pump_stop()
    assert pump == 0


def test_Arm():
    hector.arm_out()
    armpos = False
    armpos = hector.arm_isInOutPos()
    assert armpos
    hector.arm_in()
    armpos = hector.arm_isInOutPos()
    assert not armpos


def test_light_off():
    light = hector.light_off()
    assert light == 0


def test_light_on():
    light = hector.light_on()
    assert light == 1


def test_getConfig():
    conf = hector.getConfig()
    assert conf is not None


def test_a_dose_succeeds_and_can_be_aborted(monkeypatch):
    monkeypatch.setenv("HECTOR_SIM_SPEED", "50")
    sim, seen = Hector(config.config), []
    assert sim.valve_dose(3, 10)["result"] == "arm"
    sim.arm_out()
    res = sim.valve_dose(3, 100, cback=lambda ml, s: seen.append(ml))
    assert res["ok"] and res["ml"] == 100 and 0 < res["s"] < 3 and seen[-1] == 100
    threading.Timer(0.1, sim.abort).start()
    res = sim.valve_dose(3, 5000)
    assert res["result"] == "aborted" and 0 < res["ml"] < 500
    assert sim.valve_dose(4, 10)["result"] == "aborted"
    sim.clear_abort()
    assert sim.valve_dose(4, 10)["ok"]


def test_a_wrong_speed_is_ignored(monkeypatch):
    for value in ("fast", "0", "-3", "nan", "inf", ""):
        monkeypatch.setenv("HECTOR_SIM_SPEED", value)
        assert Hector(config.config).speed == 1.0
