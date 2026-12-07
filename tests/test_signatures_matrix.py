"""Positive and async-safe disambiguation tests for Milestone 3 signature matrix (#1, #2)."""

from __future__ import annotations

from collections.abc import Callable

from asyncvet.models import AnalysisReport


def _symbols(report: AnalysisReport) -> list[str]:
    return [d.symbol or "" for d in report.diagnostics]


def test_issue_1_imaging_yaml_archives_and_shutil_positive(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import shutil
import tarfile
import zipfile
from PIL import Image
import yaml

async def media_and_archives(src: str, dst: str) -> None:
    img = Image.open(src)
    img.load()
    small = img.resize((64, 64))
    rgb = small.convert("RGB")
    rgb.save(dst)

    cfg = yaml.safe_load("a: 1")
    yaml.load("b: 2")
    yaml.full_load("c: 3")
    yaml.unsafe_load("d: 4")
    yaml.dump(cfg)
    yaml.safe_dump(cfg)

    with zipfile.ZipFile("a.zip", "w") as zf:
        zf.write(src)
        zf.extractall("/tmp/out")
        zf.extract("x.txt")

    with tarfile.open("a.tar.gz", "r:gz") as tf:
        tf.extractall("/tmp/tar")
        tf.extract("y.txt")
        tf.add(src)

    shutil.make_archive("backup", "zip", "/tmp/src")
    shutil.unpack_archive("backup.zip", "/tmp/dst")
"""
    )
    syms = set(_symbols(report))
    assert "PIL.Image.open" in syms
    assert "PIL.Image.Image.load" in syms
    assert "PIL.Image.Image.save" in syms
    assert "PIL.Image.Image.resize" in syms
    assert "PIL.Image.Image.convert" in syms
    assert "yaml.safe_load" in syms
    assert "yaml.load" in syms
    assert "yaml.full_load" in syms
    assert "yaml.unsafe_load" in syms
    assert "yaml.dump" in syms
    assert "yaml.safe_dump" in syms
    assert "zipfile.ZipFile" in syms
    assert "zipfile.ZipFile.write" in syms
    assert "zipfile.ZipFile.extractall" in syms
    assert "zipfile.ZipFile.extract" in syms
    assert "tarfile.open" in syms
    assert "tarfile.TarFile.extractall" in syms
    assert "tarfile.TarFile.extract" in syms
    assert "tarfile.TarFile.add" in syms
    assert "shutil.make_archive" in syms
    assert "shutil.unpack_archive" in syms


def test_issue_2_pika_kafka_and_confluent_positive(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import confluent_kafka
import kafka
import pika

async def publish_and_consume() -> None:
    conn = pika.BlockingConnection(pika.ConnectionParameters("localhost"))
    ch = conn.channel()
    ch.queue_declare(queue="jobs")
    ch.basic_publish(exchange="", routing_key="jobs", body=b"hi")
    ch.basic_get("jobs")
    ch.start_consuming()

    prod = kafka.KafkaProducer(bootstrap_servers="localhost:9092")
    prod.send("topic", b"msg").get(timeout=5)
    prod.flush()

    cons = kafka.KafkaConsumer("topic", bootstrap_servers="localhost:9092")
    cons.poll(timeout_ms=100)
    cons.commit()

    cprod = confluent_kafka.Producer({"bootstrap.servers": "localhost:9092"})
    cprod.flush()
    ccons = confluent_kafka.Consumer({"bootstrap.servers": "localhost:9092", "group.id": "g"})
    ccons.poll(1.0)
    ccons.commit()
"""
    )
    syms = set(_symbols(report))
    assert "pika.BlockingConnection" in syms
    assert "pika.adapters.blocking_connection.BlockingChannel.queue_declare" in syms
    assert "pika.adapters.blocking_connection.BlockingChannel.basic_publish" in syms
    assert "pika.adapters.blocking_connection.BlockingChannel.basic_get" in syms
    assert "pika.adapters.blocking_connection.BlockingChannel.start_consuming" in syms
    assert "kafka.KafkaProducer" in syms
    assert "kafka.producer.future.FutureRecordMetadata.get" in syms
    assert "kafka.KafkaProducer.flush" in syms
    assert "kafka.KafkaConsumer" in syms
    assert "kafka.KafkaConsumer.poll" in syms
    assert "kafka.KafkaConsumer.commit" in syms
    assert "confluent_kafka.Producer.flush" in syms
    assert "confluent_kafka.Consumer.poll" in syms
    assert "confluent_kafka.Consumer.commit" in syms


def test_sync_db_cache_cloud_crypto_positive(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import bcrypt
import boto3
import hashlib
import pymongo
import pymysql
import redis
import sqlalchemy
from sqlalchemy.orm import Session

async def sync_infra(session: Session) -> None:
    pymysql.connect(host="localhost")
    engine = sqlalchemy.create_engine("sqlite:///:memory:")
    conn = engine.connect()
    conn.execute("SELECT 1")

    session.execute("SELECT 1")
    session.scalars("SELECT 1")
    session.query("User")
    session.flush()
    session.commit()

    r = redis.from_url("redis://localhost:6379/0")
    r.get("k")
    r.set("k", "v")
    r.delete("k")
    r.hget("h", "f")
    r.hset("h", "f", "v")
    r.pipeline()

    pymongo.MongoClient("mongodb://localhost:27017")
    boto3.client("s3")
    boto3.resource("dynamodb")

    hashlib.pbkdf2_hmac("sha256", b"pw", b"salt", 100_000)
    hashlib.scrypt(b"pw", salt=b"salt", n=16384, r=8, p=1)
    bcrypt.hashpw(b"pw", b"salt")
    bcrypt.checkpw(b"pw", b"hash")
"""
    )
    syms = set(_symbols(report))
    assert "pymysql.connect" in syms
    assert "sqlalchemy.create_engine" in syms
    assert "sqlalchemy.engine.Engine.connect" in syms
    assert "sqlalchemy.engine.Connection.execute" in syms
    assert "sqlalchemy.orm.Session.execute" in syms
    assert "sqlalchemy.orm.Session.scalars" in syms
    assert "sqlalchemy.orm.Session.query" in syms
    assert "sqlalchemy.orm.Session.flush" in syms
    assert "sqlalchemy.orm.Session.commit" in syms
    assert "redis.from_url" in syms
    assert "redis.Redis.get" in syms
    assert "redis.Redis.set" in syms
    assert "redis.Redis.delete" in syms
    assert "redis.Redis.hget" in syms
    assert "redis.Redis.hset" in syms
    assert "redis.Redis.pipeline" in syms
    assert "pymongo.MongoClient" in syms
    assert "boto3.client" in syms
    assert "boto3.resource" in syms
    assert "hashlib.pbkdf2_hmac" in syms
    assert "hashlib.scrypt" in syms
    assert "bcrypt.hashpw" in syms
    assert "bcrypt.checkpw" in syms


def test_async_counterparts_and_offloads_never_false_positive(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import shutil
import tarfile
import zipfile
import aioboto3
import aiohttp
import anyio
import bcrypt
import httpx
from motor.motor_asyncio import AsyncIOMotorClient
from PIL import Image
import pika
import kafka
from redis.asyncio import Redis as AsyncRedis, from_url as async_redis_from_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
import yaml

async def all_async_or_offloaded(url: str, async_sess: AsyncSession) -> None:
    ar = AsyncRedis(host="localhost")
    await ar.get("k")
    await ar.set("k", "v")
    ar2 = await async_redis_from_url("redis://localhost:6379/0")
    await ar2.hget("h", "f")

    _engine = create_async_engine("postgresql+asyncpg://u:p@localhost/db")
    await async_sess.execute("SELECT 1")
    await async_sess.commit()

    async with httpx.AsyncClient() as hclient:
        await hclient.get(url)
    async with aiohttp.ClientSession() as aclient:
        await aclient.get(url)

    _mongo = AsyncIOMotorClient("mongodb://localhost:27017")
    _aws = aioboto3.Session()

    await asyncio.to_thread(Image.open, "photo.png")
    await asyncio.to_thread(yaml.safe_load, "a: 1")
    await asyncio.to_thread(bcrypt.hashpw, b"pw", b"salt")
    await anyio.to_thread.run_sync(zipfile.ZipFile, "a.zip")
    await anyio.to_thread.run_sync(tarfile.open, "a.tar.gz")
    await asyncio.to_thread(shutil.make_archive, "b", "zip", "/tmp/x")
    await asyncio.to_thread(pika.BlockingConnection, pika.ConnectionParameters("localhost"))
    await asyncio.to_thread(kafka.KafkaProducer, bootstrap_servers="localhost:9092")
"""
    )
    assert report.diagnostics == ()


def test_tarfile_class_constructor_direct_transitive_and_offloaded(
    analyze_source: Callable[..., AnalysisReport],
) -> None:
    report = analyze_source(
        """
import asyncio
import tarfile

def open_tar_sync(path: str) -> tarfile.TarFile:
    return tarfile.TarFile(path)

async def bad_tar(path: str) -> None:
    tf = tarfile.TarFile(path)
    _ = tf
    _tf2 = open_tar_sync(path)

async def good_tar(path: str) -> None:
    await asyncio.to_thread(tarfile.TarFile, path)
    await asyncio.to_thread(open_tar_sync, path)
"""
    )
    assert [(d.rule_id, d.symbol) for d in report.diagnostics] == [
        ("AV001", "tarfile.TarFile"),
        ("AV002", "tarfile.TarFile"),
    ]
