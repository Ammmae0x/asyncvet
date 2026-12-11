"""Built-in knowledge base of blocking calls, offload wrappers, and concurrency primitives."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BlockingSignature:
    """Descriptor for a known blocking standard-library or third-party callable."""

    qualified_name: str
    summary: str
    suggestion: str
    category: str = "io"


def _build_blocking_signatures() -> dict[str, BlockingSignature]:
    sigs: list[BlockingSignature] = [
        BlockingSignature(
            "time.sleep",
            "blocks the entire event loop thread for the sleep duration",
            "Use `await asyncio.sleep(...)` instead.",
            "sleep",
        ),
        BlockingSignature(
            "builtins.open",
            "performs synchronous disk I/O on the event loop thread",
            "Wrap file I/O with `await asyncio.to_thread(...)` or use `aiofiles`.",
            "filesystem",
        ),
        BlockingSignature(
            "io.open",
            "performs synchronous disk I/O on the event loop thread",
            "Wrap file I/O with `await asyncio.to_thread(...)` or use `aiofiles`.",
            "filesystem",
        ),
        BlockingSignature(
            "builtins.input",
            "blocks the event loop waiting for standard input",
            "Read stdin asynchronously or offload with `await asyncio.to_thread(input, ...)`.",
            "io",
        ),
        # urllib
        BlockingSignature(
            "urllib.request.urlopen",
            "performs synchronous HTTP/network I/O on the event loop",
            "Use an async HTTP client such as `httpx.AsyncClient` or `aiohttp`.",
            "network",
        ),
        BlockingSignature(
            "urllib.request.urlretrieve",
            "performs synchronous network and disk I/O on the event loop",
            "Stream downloads with `httpx.AsyncClient` or offload via `asyncio.to_thread`.",
            "network",
        ),
        # socket
        BlockingSignature(
            "socket.create_connection",
            "performs blocking DNS resolution and TCP connect on the event loop",
            "Use `await asyncio.open_connection(...)` or `loop.create_connection(...)`.",
            "network",
        ),
        BlockingSignature(
            "socket.getaddrinfo",
            "performs synchronous DNS resolution that can stall the event loop",
            "Use `await loop.getaddrinfo(...)` instead.",
            "network",
        ),
        BlockingSignature(
            "socket.gethostbyname",
            "performs synchronous DNS resolution that can stall the event loop",
            "Use `await loop.getaddrinfo(...)` instead.",
            "network",
        ),
        BlockingSignature(
            "socket.gethostbyaddr",
            "performs synchronous reverse DNS lookup on the event loop",
            "Use `await loop.getnameinfo(...)` instead.",
            "network",
        ),
        # subprocess / os process execution
        BlockingSignature(
            "subprocess.run",
            "blocks the event loop until the child process exits",
            "Use `await asyncio.create_subprocess_exec(...)` or `await asyncio.to_thread(...)`.",
            "subprocess",
        ),
        BlockingSignature(
            "subprocess.call",
            "blocks the event loop until the child process exits",
            "Use `await asyncio.create_subprocess_exec(...)`.",
            "subprocess",
        ),
        BlockingSignature(
            "subprocess.check_call",
            "blocks the event loop until the child process exits",
            "Use `await asyncio.create_subprocess_exec(...)`.",
            "subprocess",
        ),
        BlockingSignature(
            "subprocess.check_output",
            "blocks the event loop while reading subprocess output",
            "Use `await asyncio.create_subprocess_exec(...)` and `await proc.communicate()`.",
            "subprocess",
        ),
        BlockingSignature(
            "subprocess.Popen.communicate",
            "blocks the event loop waiting for child process I/O",
            "Use `await asyncio.create_subprocess_exec(...)` and `await proc.communicate()`.",
            "subprocess",
        ),
        BlockingSignature(
            "subprocess.Popen.wait",
            "blocks the event loop waiting for child process termination",
            "Use `await asyncio.create_subprocess_exec(...)` and `await proc.wait()`.",
            "subprocess",
        ),
        BlockingSignature(
            "os.system",
            "blocks the event loop in a shell subprocess",
            "Use `await asyncio.create_subprocess_exec(...)`.",
            "subprocess",
        ),
        BlockingSignature(
            "os.popen",
            "opens a blocking pipe to a shell subprocess",
            "Use `await asyncio.create_subprocess_exec(...)`.",
            "subprocess",
        ),
        # pathlib / shutil / glob / os filesystem
        BlockingSignature(
            "pathlib.Path.read_text",
            "performs synchronous file read on the event loop",
            "Use `await asyncio.to_thread(path.read_text, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "pathlib.Path.read_bytes",
            "performs synchronous file read on the event loop",
            "Use `await asyncio.to_thread(path.read_bytes)`.",
            "filesystem",
        ),
        BlockingSignature(
            "pathlib.Path.write_text",
            "performs synchronous file write on the event loop",
            "Use `await asyncio.to_thread(path.write_text, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "pathlib.Path.write_bytes",
            "performs synchronous file write on the event loop",
            "Use `await asyncio.to_thread(path.write_bytes, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "pathlib.Path.open",
            "opens a synchronous file handle on the event loop",
            "Use `await asyncio.to_thread(...)` or `aiofiles`.",
            "filesystem",
        ),
        BlockingSignature(
            "os.walk",
            "synchronously traverses directories on the event loop",
            "Offload via `await asyncio.to_thread(lambda: list(os.walk(...)))`.",
            "filesystem",
        ),
        BlockingSignature(
            "os.scandir",
            "synchronously scans a directory on the event loop",
            "Offload directory scanning via `await asyncio.to_thread(...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "glob.glob",
            "synchronously scans filesystem entries on the event loop",
            "Offload `glob.glob` via `await asyncio.to_thread(glob.glob, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "shutil.copy",
            "performs synchronous file copy on the event loop",
            "Offload with `await asyncio.to_thread(shutil.copy, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "shutil.copy2",
            "performs synchronous file copy on the event loop",
            "Offload with `await asyncio.to_thread(shutil.copy2, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "shutil.copyfile",
            "performs synchronous file copy on the event loop",
            "Offload with `await asyncio.to_thread(shutil.copyfile, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "shutil.copytree",
            "performs synchronous recursive directory copy on the event loop",
            "Offload with `await asyncio.to_thread(shutil.copytree, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "shutil.rmtree",
            "performs synchronous recursive directory deletion on the event loop",
            "Offload with `await asyncio.to_thread(shutil.rmtree, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "shutil.move",
            "performs synchronous file move on the event loop",
            "Offload with `await asyncio.to_thread(shutil.move, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "shutil.make_archive",
            "builds an archive synchronously on the event loop",
            "Offload with `await asyncio.to_thread(shutil.make_archive, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "shutil.unpack_archive",
            "extracts an archive synchronously on the event loop",
            "Offload with `await asyncio.to_thread(shutil.unpack_archive, ...)`.",
            "filesystem",
        ),
        # Imaging / YAML / Archives (#1)
        BlockingSignature(
            "PIL.Image.open",
            "opens and parses image metadata synchronously on the event loop",
            "Offload with `await asyncio.to_thread(Image.open, ...)`.",
            "cpu",
        ),
        BlockingSignature(
            "zipfile.ZipFile",
            "opens a ZIP archive synchronously on the event loop",
            "Offload ZIP operations via `await asyncio.to_thread(...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "tarfile.open",
            "opens a TAR archive synchronously on the event loop",
            "Offload TAR operations via `await asyncio.to_thread(...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "tarfile.TarFile",
            "opens a TAR archive synchronously on the event loop",
            "Offload TAR operations via `await asyncio.to_thread(...)`.",
            "filesystem",
        ),
        # Spreadsheet and dataframe I/O (#22)
        BlockingSignature(
            "openpyxl.load_workbook",
            "reads and parses a workbook synchronously on the event loop",
            "Use `await asyncio.to_thread(openpyxl.load_workbook, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "pandas.read_csv",
            "reads and parses CSV data synchronously on the event loop",
            "Use `await asyncio.to_thread(pandas.read_csv, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "pandas.read_excel",
            "reads and parses spreadsheet data synchronously on the event loop",
            "Use `await asyncio.to_thread(pandas.read_excel, ...)`.",
            "filesystem",
        ),
        BlockingSignature(
            "pandas.read_sql",
            "reads SQL results synchronously on the event loop",
            "Offload with `asyncio.to_thread`; open thread-bound connections in the worker.",
            "database",
        ),
        # DB / Cache / SDKs / Crypto
        BlockingSignature(
            "sqlite3.connect",
            "opens a synchronous SQLite connection on the event loop",
            "Use `aiosqlite` or offload SQLite work via `await asyncio.to_thread(...)`.",
            "database",
        ),
        BlockingSignature(
            "psycopg2.connect",
            "opens a blocking PostgreSQL connection on the event loop",
            "Use an async driver like `asyncpg` or `psycopg` (`AsyncConnection`).",
            "database",
        ),
        BlockingSignature(
            "pymysql.connect",
            "opens a blocking MySQL connection on the event loop",
            "Use an async MySQL driver like `aiomysql` or `asyncmy`.",
            "database",
        ),
        BlockingSignature(
            "sqlalchemy.create_engine",
            "creates a synchronous SQLAlchemy Engine whose queries block the event loop",
            "Use `sqlalchemy.ext.asyncio.create_async_engine` and `AsyncSession`.",
            "database",
        ),
        BlockingSignature(
            "sqlalchemy.engine.Engine.connect",
            "acquires a synchronous SQLAlchemy connection on the event loop",
            "Use `async with async_engine.connect() as conn:` with `create_async_engine`.",
            "database",
        ),
        BlockingSignature(
            "sqlalchemy.engine.Connection.execute",
            "executes synchronous SQL on the event loop thread",
            "Use `AsyncConnection.execute(...)` or offload via `await asyncio.to_thread(...)`.",
            "database",
        ),
        BlockingSignature(
            "pymongo.MongoClient",
            "uses synchronous socket I/O on the event loop",
            "Use `motor.motor_asyncio.AsyncIOMotorClient` or PyMongo's `AsyncMongoClient`.",
            "database",
        ),
        BlockingSignature(
            "redis.Redis",
            "creates a synchronous Redis client whose commands block the event loop",
            "Use `redis.asyncio.Redis` instead.",
            "database",
        ),
        BlockingSignature(
            "redis.StrictRedis",
            "creates a synchronous Redis client whose commands block the event loop",
            "Use `redis.asyncio.Redis` instead.",
            "database",
        ),
        BlockingSignature(
            "redis.from_url",
            "creates a synchronous Redis client whose commands block the event loop",
            "Use `redis.asyncio.from_url(...)` instead.",
            "database",
        ),
        # Messaging queues (#2): pika / kafka-python / confluent-kafka
        BlockingSignature(
            "pika.BlockingConnection",
            "opens a blocking AMQP connection on the event loop",
            "Use `aio_pika.connect_robust(...)` or offload via `await asyncio.to_thread(...)`.",
            "network",
        ),
        BlockingSignature(
            "kafka.KafkaProducer",
            "creates a synchronous Kafka producer using background/blocking broker metadata I/O",
            "Use `aiokafka.AIOKafkaProducer` in async services.",
            "network",
        ),
        BlockingSignature(
            "kafka.KafkaProducer.flush",
            "blocks the event loop until buffered Kafka messages flush to brokers",
            "Use `await producer.flush()` on `aiokafka.AIOKafkaProducer`.",
            "network",
        ),
        BlockingSignature(
            "kafka.producer.future.FutureRecordMetadata.get",
            "blocks the event loop waiting for Kafka broker acknowledgement",
            "Use `await producer.send_and_wait(...)` on `aiokafka.AIOKafkaProducer`.",
            "network",
        ),
        BlockingSignature(
            "kafka.KafkaConsumer",
            "creates a synchronous Kafka consumer",
            "Use `aiokafka.AIOKafkaConsumer` in async services.",
            "network",
        ),
        BlockingSignature(
            "confluent_kafka.Producer.flush",
            "blocks the event loop waiting for confluent_kafka producer flush",
            "Offload confluent_kafka flush via `await asyncio.to_thread(...)` or use `aiokafka`.",
            "network",
        ),
        BlockingSignature(
            "boto3.client",
            "creates a synchronous AWS SDK client that blocks on network calls",
            "Use `aioboto3` or offload boto3 calls via `await asyncio.to_thread(...)`.",
            "sdk",
        ),
        BlockingSignature(
            "boto3.resource",
            "creates a synchronous AWS SDK resource that blocks on network calls",
            "Use `aioboto3` or offload calls via `await asyncio.to_thread(...)`.",
            "sdk",
        ),
        BlockingSignature(
            "paramiko.SSHClient.connect",
            "performs blocking SSH handshake on the event loop",
            "Use `asyncssh` or offload via `await asyncio.to_thread(...)`.",
            "network",
        ),
        BlockingSignature(
            "paramiko.SSHClient.exec_command",
            "performs blocking SSH command execution on the event loop",
            "Use `asyncssh` or offload via `await asyncio.to_thread(...)`.",
            "network",
        ),
        BlockingSignature(
            "grpc.insecure_channel",
            "creates a synchronous gRPC channel performing blocking network I/O on the event loop",
            "Use `grpc.aio.insecure_channel` instead.",
            "network",
        ),
        BlockingSignature(
            "grpc.secure_channel",
            "creates a synchronous gRPC channel performing blocking network I/O on the event loop",
            "Use `grpc.aio.secure_channel` instead.",
            "network",
        ),
        BlockingSignature(
            "dns.resolver.resolve",
            "performs synchronous DNS resolution on the event loop",
            "Use `dns.asyncresolver.resolve` or offload via `await asyncio.to_thread(...)`.",
            "network",
        ),
        BlockingSignature(
            "dns.resolver.query",
            "performs synchronous DNS query on the event loop",
            "Use `dns.asyncresolver.resolve` or offload via `await asyncio.to_thread(...)`.",
            "network",
        ),
        BlockingSignature(
            "dns.resolver.Resolver.resolve",
            "performs synchronous DNS resolution via `dns.resolver.Resolver` on the event loop",
            (
                "Use `dns.asyncresolver.Resolver.resolve` or offload via "
                "`await asyncio.to_thread(...)`."
            ),
            "network",
        ),
        BlockingSignature(
            "dns.resolver.Resolver.query",
            "performs synchronous DNS query via `dns.resolver.Resolver` on the event loop",
            (
                "Use `dns.asyncresolver.Resolver.resolve` or offload via "
                "`await asyncio.to_thread(...)`."
            ),
            "network",
        ),
        BlockingSignature(
            "ldap3.Connection",
            "performs synchronous LDAP connection I/O on the event loop",
            "Offload `ldap3` calls via `await asyncio.to_thread(...)`.",
            "network",
        ),
        BlockingSignature(
            "ldap3.Server",
            "performs synchronous LDAP server discovery I/O on the event loop",
            "Offload `ldap3` calls via `await asyncio.to_thread(...)`.",
            "network",
        ),
        BlockingSignature(
            "hashlib.pbkdf2_hmac",
            "runs CPU-intensive key derivation directly on the event loop",
            "Offload CPU-heavy hashing via `await asyncio.to_thread(hashlib.pbkdf2_hmac, ...)`.",
            "cpu",
        ),
        BlockingSignature(
            "hashlib.scrypt",
            "runs CPU-intensive key derivation directly on the event loop",
            "Offload CPU-heavy hashing via `await asyncio.to_thread(hashlib.scrypt, ...)`.",
            "cpu",
        ),
        BlockingSignature(
            "bcrypt.hashpw",
            "runs CPU-intensive password hashing directly on the event loop",
            "Offload via `await asyncio.to_thread(bcrypt.hashpw, ...)`.",
            "cpu",
        ),
        BlockingSignature(
            "bcrypt.checkpw",
            "runs CPU-intensive password verification directly on the event loop",
            "Offload via `await asyncio.to_thread(bcrypt.checkpw, ...)`.",
            "cpu",
        ),
    ]

    for method in ("get", "post", "put", "patch", "delete", "head", "options", "request"):
        sigs.append(
            BlockingSignature(
                f"requests.{method}",
                "performs synchronous HTTP I/O on the event loop",
                "Use `httpx.AsyncClient` or `aiohttp.ClientSession` instead.",
                "network",
            )
        )
        sigs.append(
            BlockingSignature(
                f"requests.Session.{method}",
                "performs synchronous HTTP I/O via `requests.Session` on the event loop",
                "Use `httpx.AsyncClient` or `aiohttp.ClientSession` instead.",
                "network",
            )
        )
        sigs.append(
            BlockingSignature(
                f"httpx.{method}",
                "performs synchronous HTTP I/O via top-level `httpx` call on the event loop",
                "Use `async with httpx.AsyncClient() as client:` and `await client."
                f"{method}(...)`.",
                "network",
            )
        )
        sigs.append(
            BlockingSignature(
                f"httpx.Client.{method}",
                "performs synchronous HTTP I/O via `httpx.Client` on the event loop",
                f"Use `httpx.AsyncClient` and `await client.{method}(...)`.",
                "network",
            )
        )

    sigs.append(
        BlockingSignature(
            "requests.Session.send",
            "performs synchronous HTTP I/O via `requests.Session.send` on the event loop",
            "Use `httpx.AsyncClient` or `aiohttp.ClientSession` instead.",
            "network",
        )
    )
    sigs.append(
        BlockingSignature(
            "httpx.Client.send",
            "performs synchronous HTTP I/O via `httpx.Client.send` on the event loop",
            "Use `httpx.AsyncClient` instead.",
            "network",
        )
    )

    for pil_op in ("load", "save", "resize", "convert"):
        sigs.append(
            BlockingSignature(
                f"PIL.Image.Image.{pil_op}",
                f"runs CPU/disk image operation `Image.{pil_op}` on the event loop",
                f"Offload `img.{pil_op}(...)` with `await asyncio.to_thread(...)`.",
                "cpu",
            )
        )

    for yaml_op in ("load", "safe_load", "full_load", "unsafe_load", "dump", "safe_dump"):
        sigs.append(
            BlockingSignature(
                f"yaml.{yaml_op}",
                f"parses/serializes YAML synchronously via `yaml.{yaml_op}` on the event loop",
                f"Offload large YAML work with `await asyncio.to_thread(yaml.{yaml_op}, ...)`.",
                "cpu",
            )
        )

    for zip_op in ("extractall", "extract", "write"):
        sigs.append(
            BlockingSignature(
                f"zipfile.ZipFile.{zip_op}",
                f"performs synchronous ZIP I/O via `ZipFile.{zip_op}` on the event loop",
                f"Offload `zf.{zip_op}(...)` with `await asyncio.to_thread(...)`.",
                "filesystem",
            )
        )

    for tar_op in ("extractall", "extract", "add"):
        sigs.append(
            BlockingSignature(
                f"tarfile.TarFile.{tar_op}",
                f"performs synchronous TAR I/O via `TarFile.{tar_op}` on the event loop",
                f"Offload `tf.{tar_op}(...)` with `await asyncio.to_thread(...)`.",
                "filesystem",
            )
        )

    for sftp_op in ("get", "put", "listdir"):
        sigs.append(
            BlockingSignature(
                f"paramiko.SFTPClient.{sftp_op}",
                f"performs blocking SFTP I/O via `SFTPClient.{sftp_op}` on the event loop",
                "Use `asyncssh` or offload via `await asyncio.to_thread(...)`.",
                "network",
            )
        )

    for pika_op in (
        "basic_publish",
        "basic_get",
        "start_consuming",
        "queue_declare",
        "basic_consume",
        "consume",
    ):
        sigs.append(
            BlockingSignature(
                f"pika.adapters.blocking_connection.BlockingChannel.{pika_op}",
                f"executes blocking AMQP operation `BlockingChannel.{pika_op}` on the event loop",
                "Use `aio_pika` or offload blocking pika work via `await asyncio.to_thread(...)`.",
                "network",
            )
        )

    for kafka_op in ("poll", "commit"):
        sigs.append(
            BlockingSignature(
                f"kafka.KafkaConsumer.{kafka_op}",
                f"blocks waiting on Kafka consumer `{kafka_op}`",
                "Use `aiokafka.AIOKafkaConsumer` instead.",
                "network",
            )
        )
        sigs.append(
            BlockingSignature(
                f"confluent_kafka.Consumer.{kafka_op}",
                f"blocks the event loop calling `confluent_kafka.Consumer.{kafka_op}`",
                "Offload via `await asyncio.to_thread(...)` or use `aiokafka.AIOKafkaConsumer`.",
                "network",
            )
        )

    for sa_op in ("execute", "commit", "scalars", "query", "flush"):
        sigs.append(
            BlockingSignature(
                f"sqlalchemy.orm.Session.{sa_op}",
                f"executes synchronous SQLAlchemy ORM `{sa_op}` on the event loop",
                "Use `sqlalchemy.ext.asyncio.AsyncSession` and `await` ORM calls.",
                "database",
            )
        )

    for redis_cls in ("redis.Redis", "redis.StrictRedis"):
        for redis_op in ("get", "set", "delete", "hget", "hset", "pipeline"):
            sigs.append(
                BlockingSignature(
                    f"{redis_cls}.{redis_op}",
                    f"runs synchronous Redis command `{redis_cls}.{redis_op}` on the event loop",
                    f"Use `redis.asyncio.Redis` and `await client.{redis_op}(...)`.",
                    "database",
                )
            )

    for search_cls, async_cls in (
        ("elasticsearch.Elasticsearch", "elasticsearch.AsyncElasticsearch"),
        ("opensearchpy.OpenSearch", "opensearchpy.AsyncOpenSearch"),
    ):
        for search_op in ("search", "index", "get", "delete", "bulk"):
            sigs.append(
                BlockingSignature(
                    f"{search_cls}.{search_op}",
                    f"executes synchronous search I/O `{search_cls}.{search_op}` on the event loop",
                    f"Use `{async_cls}` and `await client.{search_op}(...)` "
                    "or `asyncio.to_thread`.",
                    "network",
                )
            )

    for gcs_op in (
        "upload_from_filename",
        "upload_from_string",
        "download_to_filename",
        "download_as_bytes",
    ):
        sigs.append(
            BlockingSignature(
                f"google.cloud.storage.Blob.{gcs_op}",
                f"performs blocking GCS transfer `Blob.{gcs_op}` on the event loop",
                "Use `gcloud-aio-storage` or offload via `await asyncio.to_thread(...)`.",
                "network",
            )
        )

    for az_op in ("upload_blob", "download_blob", "delete_blob"):
        sigs.append(
            BlockingSignature(
                f"azure.storage.blob.BlobClient.{az_op}",
                f"performs blocking Azure Blob I/O `BlobClient.{az_op}` on the event loop",
                f"Use `azure.storage.blob.aio.BlobClient` and `await blob.{az_op}(...)`.",
                "network",
            )
        )

    return {sig.qualified_name: sig for sig in sigs}


BLOCKING_SIGNATURES: dict[str, BlockingSignature] = _build_blocking_signatures()

# Callables that safely offload a synchronous function to a worker thread/executor.
# Maps qualified name (or method suffix) -> 0-based positional index of target callable arg.
OFFLOAD_CALLABLES: dict[str, int] = {
    "asyncio.to_thread": 0,
    "asyncio.AbstractEventLoop.run_in_executor": 1,
    "anyio.to_thread.run_sync": 0,
    "anyio.to_process.run_sync": 0,
    "trio.to_thread.run_sync": 0,
    "concurrent.futures.ThreadPoolExecutor.submit": 0,
    "concurrent.futures.ProcessPoolExecutor.submit": 0,
    "concurrent.futures.Executor.submit": 0,
    "concurrent.futures.thread.ThreadPoolExecutor.submit": 0,
    "concurrent.futures.process.ProcessPoolExecutor.submit": 0,
    "starlette.concurrency.run_in_threadpool": 0,
    "fastapi.concurrency.run_in_threadpool": 0,
    "asgiref.sync.sync_to_async": 0,
}

OFFLOAD_METHOD_NAMES: dict[str, int] = {
    "run_in_executor": 1,
}

# Blocking iterator calls checked by AV012 when used as the direct iterable of `for ... in ...`.
BLOCKING_ITERATOR_CALLS: dict[str, str] = {
    "os.walk": "Iterate directory trees in a worker thread via `await asyncio.to_thread(...)`.",
    "os.scandir": "Scan directories in a worker thread via `await asyncio.to_thread(...)`.",
    "glob.glob": "Collect glob matches in a worker thread via `await asyncio.to_thread(...)`.",
    "glob.iglob": "Collect glob matches in a worker thread via `await asyncio.to_thread(...)`.",
    "pathlib.Path.glob": (
        "Offload `Path.glob` via `await asyncio.to_thread(lambda: list(p.glob(...)))`."
    ),
    "pathlib.Path.rglob": (
        "Offload `Path.rglob` via `await asyncio.to_thread(lambda: list(p.rglob(...)))`."
    ),
    "pathlib.Path.iterdir": "Offload `Path.iterdir` via `await asyncio.to_thread(...)`.",
    "fileinput.input": "Read files asynchronously or offload via `await asyncio.to_thread(...)`.",
    "builtins.open": (
        "Iterating a synchronous file handle blocks the loop; use `aiofiles` or `to_thread`."
    ),
    "io.open": (
        "Iterating a synchronous file handle blocks the loop; use `aiofiles` or `to_thread`."
    ),
}

# Synchronous lock constructors flagged by AV003 when acquired inside async def.
SYNC_LOCK_TYPES: frozenset[str] = frozenset(
    {
        "threading.Lock",
        "threading.RLock",
        "threading.Semaphore",
        "threading.BoundedSemaphore",
        "threading.Condition",
    }
)

# Async-safe semaphore / limiter names recognized by AV006.
ASYNC_LIMITER_NAMES: frozenset[str] = frozenset(
    {
        "Semaphore",
        "BoundedSemaphore",
        "CapacityLimiter",
        "asyncio.Semaphore",
        "asyncio.BoundedSemaphore",
        "anyio.CapacityLimiter",
    }
)

# Nested event-loop entry points flagged by AV004.
NESTED_LOOP_FUNCTIONS: frozenset[str] = frozenset({"asyncio.run"})
NESTED_LOOP_METHODS: frozenset[str] = frozenset({"run_until_complete", "run_forever"})

# Decorators whose `async def` functions return an async context manager rather than a coroutine.
ASYNC_CM_DECORATORS: frozenset[str] = frozenset(
    {
        "asynccontextmanager",
        "contextlib.asynccontextmanager",
    }
)

# Async client/session/connection/pool constructors tracked by AV017 for resource closure.
ASYNC_RESOURCE_CONSTRUCTORS: dict[str, str] = {
    "aiohttp.ClientSession": (
        "Open sessions with `async with aiohttp.ClientSession() as session:` "
        "or call `await session.close()`."
    ),
    "aiohttp.client.ClientSession": (
        "Open sessions with `async with aiohttp.ClientSession() as session:` "
        "or call `await session.close()`."
    ),
    "httpx.AsyncClient": (
        "Open clients with `async with httpx.AsyncClient() as client:` "
        "or call `await client.aclose()`."
    ),
    "httpx._client.AsyncClient": (
        "Open clients with `async with httpx.AsyncClient() as client:` "
        "or call `await client.aclose()`."
    ),
    "aiosqlite.connect": (
        "Open connections with `async with aiosqlite.connect(...) as db:` "
        "or call `await db.close()`."
    ),
    "aiosqlite.core.connect": (
        "Open connections with `async with aiosqlite.connect(...) as db:` "
        "or call `await db.close()`."
    ),
    "websockets.connect": (
        "Open connections with `async with websockets.connect(...) as ws:` "
        "or call `await ws.close()`."
    ),
    "websockets.client.connect": (
        "Open connections with `async with websockets.connect(...) as ws:` "
        "or call `await ws.close()`."
    ),
    "websockets.asyncio.client.connect": (
        "Open connections with `async with websockets.connect(...) as ws:` "
        "or call `await ws.close()`."
    ),
    "asyncpg.connect": (
        "Open connections with `async with asyncpg.connect(...) as conn:` "
        "or call `await conn.close()`."
    ),
    "asyncpg.connection.connect": (
        "Open connections with `async with asyncpg.connect(...) as conn:` "
        "or call `await conn.close()`."
    ),
    "asyncpg.create_pool": (
        "Manage pools with `async with asyncpg.create_pool(...) as pool:` "
        "or call `await pool.close()`."
    ),
    "asyncpg.pool.create_pool": (
        "Manage pools with `async with asyncpg.create_pool(...) as pool:` "
        "or call `await pool.close()`."
    ),
}
