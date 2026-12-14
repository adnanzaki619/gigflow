import pytest

from job_agent import profile
from job_agent.config import SAMPLE_PROFILE


def test_sample_profile_is_valid():
    p = profile.load_profile(SAMPLE_PROFILE)
    assert profile.get(p, "availability.start_date") == "immediately"
    assert profile.get(p, "work_authorization.canada.authorized") is True
    assert "Kotlin" in profile.get(p, "skills.has")


def test_ask_values_need_a_human():
    p = profile.load_profile(SAMPLE_PROFILE)
    with pytest.raises(profile.NeedsHuman):
        profile.get(p, "voluntary_self_identification.gender")
    with pytest.raises(KeyError):
        profile.get(p, "no.such.key")


def test_missing_section_is_rejected():
    with pytest.raises(profile.ProfileError):
        profile.validate_profile({"contact": {}})


def test_contact_terms():
    p = profile.load_profile(SAMPLE_PROFILE)
    assert profile.contact_terms(p)["email"] == "alex@example.com"
