import redis

from app.core.config import settings

# Valkey speaks the Redis protocol, so the redis client is used. The client
# holds a lazy connection pool: nothing connects until the first command, so
# importing this module does not require Valkey to be running.
# Closed in the FastAPI lifespan (app.main).
valkey = redis.Redis.from_url(
    settings.valkey_url,
    socket_connect_timeout=2,  # seconds to establish a connection
    socket_timeout=2,  # seconds to wait for a reply
    health_check_interval=30,  # re-validate idle pooled connections
)
