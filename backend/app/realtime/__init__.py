"""Role-scoped real-time dashboard event broker supporting SSE and WebSockets."""

from app.realtime.broker import RealtimeEventBroker, actor_can_receive_event

__all__ = ["RealtimeEventBroker", "actor_can_receive_event"]
