"""How the playbooks read a switch set by hand, as the pages describe it and the web UI's checks use it."""

import pytest
from usas_web.readings import (
    OFF,
    ON,
    REFUSED,
    TEMPLATE,
    UNKNOWN,
    Plain,
    ReadUnsafe,
    Unsafe,
    certainly_off,
    certainly_on,
    readable_int,
    switch_reading,
    templated,
    ui_switch,
    ui_switch_text,
)

WORDS = ("true", "false", "yes", "no", "on", "off", "1", "0")


@pytest.mark.parametrize(("value", "reading"), [
    (True, ON), (False, OFF), ("true", ON), ("Yes", ON), ("ON", ON), ("1", ON), (1, ON), (1.0, ON),
    ("false", OFF), ("off", OFF), ("f", OFF), ("y", OFF), ("t", OFF), (" true", OFF), (0, OFF), (2, OFF), (None, OFF),
    ("anything", OFF), (Plain("{{ x }}"), TEMPLATE), ("{% if a %}1{% endif %}", TEMPLATE), (Unsafe("{{ x }}"), OFF),
    ([1], UNKNOWN), ({"a": 1}, UNKNOWN),
])
def test_the_bool_filter(value, reading):
    assert switch_reading("vm_disk_encryption", value, WORDS) == reading


@pytest.mark.parametrize(("value", "reading"), [
    (True, ON), ("y", ON), ("T", ON), (" yes ", ON), (1, ON), ("n", OFF), ("F", OFF), (" off", OFF), (0, OFF),
    (0.0, OFF), ("nope", REFUSED), (2, REFUSED), (None, REFUSED), (Plain("{{ x }}"), TEMPLATE), ([True], REFUSED),
    ({"a": 1}, REFUSED), ([Plain("{{ true }}")], REFUSED), ({"verify": Plain("{{ false }}")}, REFUSED),
])
def test_a_modules_bool_argument(value, reading):
    assert switch_reading("pve_validate_certs", value) == reading


@pytest.mark.parametrize(("value", "reading"), [
    (True, ON), ("TRUE", ON), ("false", OFF), ("yes", REFUSED), (1, REFUSED), (" true", REFUSED), (None, REFUSED),
    ([True], REFUSED), (Plain("{{ x }}"), TEMPLATE),
])
def test_the_updates_roles_true_or_false(value, reading):
    assert switch_reading("updates_snapshot", value) == reading


@pytest.mark.parametrize(("value", "reading"), [
    (True, ON), ("Yes", ON), (1, ON), ("off", OFF), (0, OFF), ("y", REFUSED), (2, REFUSED), (None, REFUSED),
])
def test_provision_bool_words(value, reading):
    assert switch_reading("autoinstall_tmp_noexec", value, WORDS) == reading


def test_the_web_uis_own_switch():
    # On only where the stored value clearly asks for it: anything else, a template too, is off.
    for value in (True, "true", "on", "YES", "1", 1, ReadUnsafe("true")):
        assert ui_switch(value) and switch_reading("webui_authorize_ui_key", value) == ON
        assert ui_switch_text(value) == "the web UI reads it as on"
    for value in (False, "false", "OFF", "no", "0", 0, None, "", 0.0, "f", "n", " true", "{{ x }}", Plain("{{ x }}"),
                  "banana", ReadUnsafe("{{ true }}"), [], {}):
        assert not ui_switch(value) and switch_reading("webui_authorize_ui_key", value) == OFF
        assert ui_switch_text(value) == "the web UI reads it as off"


def test_helpers():
    assert certainly_on("vm_secure_boot", "yes") and not certainly_on("vm_secure_boot", "{{ x }}")
    assert certainly_off("vm_secure_boot", "no") and not certainly_off("vm_secure_boot", "{{ x }}")
    assert templated(["a", {"b": "{# c #}"}]) and not templated([Unsafe("{{ x }}")]) and not templated(3)
    assert readable_int(8006) == 8006 and readable_int(" 8006 ") == 8006 and readable_int("{{ port }}") is None
    assert readable_int(True) is None and readable_int("٣") is None and readable_int(None) is None
