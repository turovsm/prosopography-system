from celery import Celery

from app.core.config import Settings, get_settings

EXTRACT_DOCUMENT_TASK_NAME = "prosopo.extract_document"


def create_celery_app(settings: Settings | None = None) -> Celery:
    cfg = settings or get_settings()
    broker_url = cfg.redis.build_url(db=cfg.celery.broker_db)
    result_backend_url = cfg.redis.build_url(db=cfg.celery.result_backend_db)

    app = Celery(
        "prosopography",
        broker=broker_url,
        backend=result_backend_url,
        include=["app.infrastructure.messaging.tasks"],
    )
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_default_queue=cfg.celery.standard_queue,
        task_queues={
            cfg.celery.priority_queue: {
                "exchange": cfg.celery.priority_queue,
                "routing_key": cfg.celery.priority_queue,
            },
            cfg.celery.standard_queue: {
                "exchange": cfg.celery.standard_queue,
                "routing_key": cfg.celery.standard_queue,
            },
        },
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        worker_prefetch_multiplier=cfg.celery.worker_prefetch_multiplier,
        task_soft_time_limit=cfg.celery.task_soft_time_limit_seconds,
        task_time_limit=cfg.celery.task_time_limit_seconds,
        broker_connection_retry=False,
        broker_connection_retry_on_startup=True,
        broker_transport_options={
            "socket_timeout": cfg.redis.socket_timeout_seconds,
            "socket_connect_timeout": cfg.redis.socket_connect_timeout_seconds,
        },
        result_backend_transport_options={
            "socket_timeout": cfg.redis.socket_timeout_seconds,
            "socket_connect_timeout": cfg.redis.socket_connect_timeout_seconds,
        },
    )
    return app


celery_app = create_celery_app()
