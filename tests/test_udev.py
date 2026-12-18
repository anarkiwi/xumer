"""The udev rule."""

from xumer import udev


def test_rule_matches_ids_and_product():
    lines = [line for line in udev.rule_text().splitlines() if not line.startswith("#")]
    app, dfu = [line for line in lines if line]
    assert 'ATTR{idVendor}=="1209"' in app and 'ATTR{idProduct}=="0001"' in app
    assert 'ATTR{product}=="xumer ZoomFloppy"' in app
    assert 'ATTR{idVendor}=="03eb"' in dfu and 'ATTR{idProduct}=="2ff0"' in dfu
    assert all('GROUP="plugdev"' in line and 'TAG+="uaccess"' in line for line in (app, dfu))


def test_install_reloads(tmp_path):
    calls = []
    path = udev.install(tmp_path / "r.rules", run=lambda argv, check: calls.append(argv))
    assert path.read_text(encoding="utf-8") == udev.rule_text()
    assert calls[0] == ["udevadm", "control", "--reload-rules"]
    assert calls[1][0:2] == ["udevadm", "trigger"]
