"""Player names and the daily ping can never mention more than the configured ping role."""

import commands
from config import ping_mentions


def test_clean_ign_strips_mention_syntax():
    assert commands._clean_ign("Dervish <@&123> McStab") == "Dervish &123> McStab"
    assert "<@" not in commands._clean_ign("<<@@&999>>")
    assert "<#" not in commands._clean_ign("x <#42> y")
    assert commands._clean_ign("  Normal   Name ") == "Normal Name"


def test_ping_mentions_only_the_ping_role():
    m = ping_mentions(555)
    assert [r.id for r in m.roles] == [555]
    assert m.users is False and m.everyone is False
