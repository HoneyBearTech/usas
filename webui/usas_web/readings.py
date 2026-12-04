"""Values as the inventory holds them, and how the playbooks read a switch set by hand.

The inventory's loader (store.load_yaml) keeps the form each string was written in: Unsafe for text tagged
``!unsafe``, which Ansible never fills in, and Plain for an untagged string, which Ansible fills in if it holds a
template. Only the loader makes a Plain value. Anything else (typed in a form, built by the web UI, or a copy made
with str() or a string method, which gives a plain str) is written as ``!unsafe`` (store._mark). So a value is
written back as a template only if it was read from the inventory as one and kept as it was.

A switch set by hand as something other than true or false is read differently by different settings: most go
through Ansible's ``bool`` filter, the Proxmox modules take pve_validate_certs as a module's bool argument, and some
roles refuse anything but a few words. switch_reading says how, for the pages (the note of a switch kept as
written) and for the web UI's own checks, which act only on a reading that is certain.
"""

from typing import Any


class Unsafe(str):
    """A value Ansible must not template (written as !unsafe)."""


class Plain(str):
    """An untagged string read from the inventory: written back untagged, as it was, so Ansible fills in a template
    in it as before. Only store.load_yaml makes one."""


# What makes Ansible treat a string as a template.
TEMPLATE_MARKS = ("{{", "{%", "{#")

ON, OFF, REFUSED, TEMPLATE, UNKNOWN = "on", "off", "refused", "template", "unknown"

# Settings a Proxmox module takes as its bool argument (validate_certs): y, yes, on, 1, true, t and n, no, off, 0,
# false, f in any case and with spaces around them; anything else stops the run.
MODULE_SWITCHES = ("pve_validate_certs",)
# Settings roles/updates/tasks/start.yml checks to be true or false in any case (`| string | lower`) before reading
# them with the bool filter.
STRICT_SWITCHES = ("updates_snapshot", "updates_k8s_drain", "updates_k8s_wait_longhorn")
# Settings roles/proxmox_vm/tasks/main.yml checks to be a real true/false or, as text in any case, one of
# provision_bool_words, before reading them with the bool filter.
WORD_SWITCHES = ("autoinstall_tmp_noexec",)
# The web UI's own switch (Defaults, "Also authorize this UI's SSH key"): no playbook reads it.
UI_SWITCH = "webui_authorize_ui_key"

# Ansible's bool filter (ansible.plugins.filter.core.to_bool), and a module's bool argument
# (ansible.module_utils.parsing.convert_bool).
FILTER_TRUE = ("yes", "on", "true", "1")
FILTER_FALSE = ("no", "off", "false", "0")
MODULE_TRUE = ("y", "yes", "on", "1", "true", "t")
MODULE_FALSE = ("n", "no", "off", "0", "false", "f")

READING_TEXT = {
    ON: "the playbooks read it as on",
    OFF: "the playbooks read it as off",
    REFUSED: "the playbooks refuse this value",
    TEMPLATE: "depends on the template",
    UNKNOWN: "the web UI can't tell how the playbooks read it",
}


def templated(value: Any) -> bool:
    """Whether Ansible would fill in a template somewhere in value: a string not tagged !unsafe that holds one, in
    value or in its items. A plain str counts as well (its origin is unknown)."""
    if isinstance(value, Unsafe):
        return False
    if isinstance(value, str):
        return any(mark in value for mark in TEMPLATE_MARKS)
    if isinstance(value, list):
        return any(templated(v) for v in value)
    if isinstance(value, dict):
        return any(templated(v) for v in value.values())
    return False


def _filter_bool(value: Any) -> str:
    """The bool filter: true, yes, on, 1 (any case, no spaces) and the int 1 are on; anything else is off (with a
    deprecation warning in ansible-core 2.20)."""
    if isinstance(value, str):
        return ON if value.lower() in FILTER_TRUE else OFF
    if isinstance(value, int | float) and not isinstance(value, bool):
        return ON if value == 1 else OFF
    if value is None:
        return OFF
    return UNKNOWN


def _ansible_string(value: Any) -> str | None:
    """`value | string` for a scalar (None for anything else)."""
    if isinstance(value, str):
        return value
    if value is None or isinstance(value, int | float):
        return str(value)
    return None


def switch_reading(name: str, value: Any, words: tuple[str, ...] = ()) -> str:
    """How the playbooks read switch name set to value: ON, OFF, REFUSED (they stop before changing anything),
    TEMPLATE (filled in by Ansible: the web UI can't tell) or UNKNOWN. words are provision_bool_words (for
    WORD_SWITCHES)."""
    if name == UI_SWITCH:
        return ON if ui_switch(value) else OFF
    if isinstance(value, bool):
        return ON if value else OFF
    if templated(value):
        return TEMPLATE
    if name in MODULE_SWITCHES:
        if isinstance(value, str):
            text = value.strip().lower()
            return ON if text in MODULE_TRUE else OFF if text in MODULE_FALSE else REFUSED
        if isinstance(value, int | float):
            return ON if value == 1 else OFF if value == 0 else REFUSED
        return UNKNOWN  # null: the module's own default applies
    text = _ansible_string(value)
    if name in STRICT_SWITCHES and (text is None or text.lower() not in ("true", "false")):
        return REFUSED
    if name in WORD_SWITCHES and (text is None or text.lower() not in words):
        return REFUSED
    return _filter_bool(value)


def ui_switch(value: Any) -> bool:
    """The web UI's own webui_authorize_ui_key: read with the bool filter's words; anything it can't read as on or
    off (a template, which nothing fills in here) counts as on, its default."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in FILTER_FALSE:
        return False
    return not (isinstance(value, int) and value == 0)


def ui_switch_text(value: Any) -> str:
    """The note's reading of webui_authorize_ui_key."""
    return "the web UI reads it as on" if ui_switch(value) else "the web UI reads it as off"


def certainly_on(name: str, value: Any, words: tuple[str, ...] = ()) -> bool:
    return switch_reading(name, value, words) == ON


def certainly_off(name: str, value: Any, words: tuple[str, ...] = ()) -> bool:
    return switch_reading(name, value, words) == OFF


def readable_int(value: Any) -> int | None:
    """A number setting as a number (an int, or digits written as text), or None if the web UI can't read it."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit() and value.strip().isascii():
        return int(value.strip())
    return None
