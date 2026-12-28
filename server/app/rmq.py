from rocketmq import ClientConfiguration, Credentials

from app.config import Settings


def build_client_configuration(settings: Settings) -> ClientConfiguration:
    """Both producer and consumer connect only to the RocketMQ Proxy address."""
    return ClientConfiguration(
        settings.rocketmq_proxy_addr,
        Credentials(),
        request_timeout=settings.rocketmq_request_timeout_seconds,
    )
