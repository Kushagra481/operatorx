"""Browser runtime: typed actions in, structured observations out. Knows nothing about agents."""

from operatorx.browser.actions import (
    ACTION_ADAPTER,
    ActionResult,
    BrowserAction,
    ErrorKind,
    GroundingSignals,
)
from operatorx.browser.executor import ActionExecutor
from operatorx.browser.network import EgressDenied, NetworkPolicy
from operatorx.browser.observation import Element, Form, Observation
from operatorx.browser.secrets import SecretVault
from operatorx.browser.session import BrowserConfig, BrowserPool, BrowserSession

__all__ = [
    "ACTION_ADAPTER",
    "ActionExecutor",
    "ActionResult",
    "BrowserAction",
    "BrowserConfig",
    "BrowserPool",
    "BrowserSession",
    "EgressDenied",
    "Element",
    "ErrorKind",
    "Form",
    "GroundingSignals",
    "NetworkPolicy",
    "Observation",
    "SecretVault",
]
