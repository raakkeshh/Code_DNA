"""Entrypoint for impact_project fixture."""

from services import AuthService, login


def main() -> bool:
    svc = AuthService()
    return login("alice") and AuthService.verify_token("tok") and svc.authenticate("alice")
