from __future__ import annotations

import ipaddress

import pytest
from hypothesis import given
from hypothesis import strategies as st
from operatorx.browser.network import EgressDenied, NetworkPolicy, host_matches

PRIVATE = [
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "100.64.0.0/10",
]


@given(
    st.sampled_from(PRIVATE).flatmap(lambda net: st.ip_addresses(v=4, network=net)),
    st.integers(1, 65535),
)
def test_private_ipv4_is_always_denied(address: ipaddress.IPv4Address, port: int) -> None:
    policy = NetworkPolicy()
    for written in (str(address), f"::ffff:{address}"):
        with pytest.raises(EgressDenied):
            policy.check_address("innocent.example", port, written)


@pytest.mark.parametrize("address", ["::1", "fe80::1", "fc00::1", "0.0.0.0", "::"])
def test_special_addresses_are_denied(address: str) -> None:
    with pytest.raises(EgressDenied):
        NetworkPolicy().check_address("innocent.example", 80, address)


def test_listed_private_host_is_scoped_to_its_port() -> None:
    policy = NetworkPolicy(private_hosts=["127.0.0.1:8100"])
    policy.check_address("127.0.0.1", 8100, "127.0.0.1")
    with pytest.raises(EgressDenied):
        policy.check_address("127.0.0.1", 5432, "127.0.0.1")


def test_allow_and_block_lists() -> None:
    policy = NetworkPolicy(allowed_domains=["example.com"], blocked_domains=["bad.example.com"])
    policy.check_host("www.example.com", 443)
    for host in ("example.org", "bad.example.com", "x.bad.example.com", "notexample.com"):
        with pytest.raises(EgressDenied):
            policy.check_host(host, 443)


@given(st.from_regex(r"[a-z]{1,10}", fullmatch=True))
def test_suffix_lookalikes_do_not_match(prefix: str) -> None:
    assert host_matches(f"{prefix}.example.com", ["*.example.com"])
    assert not host_matches(f"{prefix}example.com", ["example.com"])
    assert not host_matches(f"example.com.{prefix}", ["example.com"])
