"""FastAPI dependency providers. The app factory (`support_v2.app.create_app`) puts these objects on `app.state`."""

from fastapi import Request

from support_v2.agent.notifier import ApprovalNotifier
from support_v2.core.config import Settings
from support_v2.domain.tx import SessionFactory


def get_session_factory(request: Request) -> SessionFactory:
    factory: SessionFactory = request.app.state.session_factory
    return factory


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_notifier(request: Request) -> ApprovalNotifier:
    notifier: ApprovalNotifier = request.app.state.notifier
    return notifier
