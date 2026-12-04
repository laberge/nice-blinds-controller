"""Shared fixtures for the Nice Blinds Controller tests."""
import pytest

try:
    from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
except ImportError:
    # The retired harness, used only to test the minimum supported Home
    # Assistant release (requirements-test-legacy.txt).
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        async_fire_time_changed,
    )

    @pytest.fixture(autouse=True)
    def auto_enable_custom_integrations(enable_custom_integrations):
        """Enable loading of the custom integration in every test."""
        yield

__all__ = ["BASE_URL", "MockConfigEntry", "async_fire_time_changed"]

BASE_URL = "http://controller.test"


@pytest.fixture
def http_config():
    """HTTP config for a NiceController."""
    return {
        "base_url": BASE_URL,
        "username": "user",
        "password": "pass",
        "timeout": 10,
    }


@pytest.fixture
def device_list_xml():
    """A device list with installed and not-installed devices (adr is hex).

    The second device reports a lowercase ept ("0f") to verify that device
    IDs are normalized to uppercase hex everywhere.
    """
    return """<?xml version="1.0"?>
<devlst>
  <device installed="1" mac="AA:01" productName="Era Mat MA" adr="01" ept="01" desc="MBA 3" sta="05" pos="0" inp="0"/>
  <device installed="1" mac="AA:0F" productName="Era Mat MA" adr="01" ept="0f" desc="Office 3" sta="04" pos="100" inp="0"/>
  <device installed="0" mac="AA:20" productName="Era Mat MA" adr="01" ept="20" desc="Spare" sta="00" pos="255" inp="0"/>
  <device installed="1" mac="AA:05" productName="Era Mat MA" adr="0A" ept="05" desc="Sunroom 1" sta="02" pos="255" inp="0"/>
</devlst>"""


@pytest.fixture
def group_list_xml():
    """A group list with enabled and disabled groups."""
    return """<?xml version="1.0"?>
<grplst>
  <group num="1" enabled="1" desc="Office"/>
  <group num="2" enabled="0" desc="Disabled"/>
  <group num="3" enabled="1" desc="Sunroom"/>
</grplst>"""


@pytest.fixture
def empty_device_list_xml():
    """A device list with no installed devices."""
    return """<?xml version="1.0"?>
<devlst>
  <device installed="0" productName="Era Mat MA" adr="01" ept="01" desc="Spare" sta="00" pos="255"/>
</devlst>"""


@pytest.fixture
def group_item_xml():
    """Group 1 as the controller reports it: members are endpoints 0x01 and 0x0F of adr 01."""
    return """<?xml version="1.0"?>
<nice><data><group num="1" enabled="1" desc="Office">
  <command idx="1" adr="00" ept="FF" sub="00" evt="C2" dat="0000000000000000000000000000000000000000" />
  <command idx="2" adr="01" ept="FF" sub="00" evt="C2" dat="0000000002800000000000000000000000000000" />
</group></data></nice>"""
