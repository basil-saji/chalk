"""Verified HTTPS pools with cancellation for active provider streams."""

from contextvars import ContextVar
from functools import lru_cache
import socket
import ssl
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import getproxies, proxy_bypass

import urllib3
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import HTTPError as PoolError, SSLError, TimeoutError as PoolTimeout

from .diagnostics import log

_request_token = ContextVar("chalk_request_token", default=None)


class CancellableConnection(HTTPSConnection):
    def request(self, *args, **kwargs):
        self.owner = _request_token.get()
        self.bind_socket()
        return super().request(*args, **kwargs)

    def connect(self):
        self.owner = _request_token.get()
        start = monotonic()
        super().connect()
        log.info("provider HTTPS connection established elapsed_ms=%d", (monotonic()-start)*1000)
        self.bind_socket()

    def bind_socket(self):
        owner, sock = self.owner, self.sock
        if owner is None or sock is None:
            return

        def abort():
            if self.owner is owner and self.sock is sock:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        owner.set_abort(abort)


class HTTPSPool(HTTPSConnectionPool):
    ConnectionCls = CancellableConnection


@lru_cache(maxsize=4)
def manager(proxy):
    options = {"num_pools": 4, "maxsize": 4, "block": True, "ssl_context": ssl.create_default_context()}
    if proxy:
        parts = urlsplit(proxy if "://" in proxy else "http://"+proxy)
        headers = None
        if parts.username is not None:
            password = unquote(parts.password or "")
            headers = urllib3.make_headers(proxy_basic_auth=f"{unquote(parts.username)}:{password}")
        address = parts.netloc.rsplit("@", 1)[-1]
        pool = urllib3.ProxyManager(f"{parts.scheme}://{address}", proxy_headers=headers, **options)
    else:
        pool = urllib3.PoolManager(**options)
    pool.pool_classes_by_scheme = {**pool.pool_classes_by_scheme, "https": HTTPSPool}
    return pool


class Response:
    def __init__(self, raw, token):
        self.raw = raw
        self.token = token
        self.status = raw.status
        self.headers = raw.headers
        self.buffer = bytearray()

    def readline(self, limit):
        while True:
            end = self.buffer.find(b"\n", 0, limit)+1
            if end or len(self.buffer) >= limit:
                end = end or limit
                result = bytes(self.buffer[:end])
                del self.buffer[:end]
                return result
            more = read_bytes(self.raw.read1, 8192)
            if not more:
                result = bytes(self.buffer)
                self.buffer.clear()
                return result
            self.buffer.extend(more)

    def read(self, size):
        return read_bytes(self.raw.read, size)

    def close(self):
        if self.token:
            self.token.set_abort(None)
        self.raw.close()
        self.raw.release_conn()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class PooledOpener:
    def open(self, request, timeout):
        host = urlsplit(request.full_url).hostname
        proxy = None if proxy_bypass(host) else getproxies().get("https")
        token = getattr(request, "chalk_cancel", None)
        binding = _request_token.set(token)
        try:
            raw = manager(proxy).request(
                request.get_method(), request.full_url, body=request.data, headers=dict(request.header_items()),
                preload_content=False, redirect=False, retries=False, pool_timeout=min(2, timeout),
                timeout=urllib3.Timeout(connect=min(6, timeout), read=timeout),
            )
        except PoolTimeout as exc:
            raise URLError(TimeoutError()) from exc
        except SSLError as exc:
            cause = exc.args[0] if exc.args else None
            raise URLError(cause if isinstance(cause, ssl.SSLError) else ssl.SSLError()) from exc
        except PoolError as exc:
            raise URLError(exc.__cause__ or OSError()) from exc
        finally:
            _request_token.reset(binding)
        result = Response(raw, token)
        if not 200 <= raw.status < 300:
            raise HTTPError(request.full_url, raw.status, raw.reason, raw.headers, result)
        return result


def build_opener():
    return PooledOpener()


def read_bytes(read, size):
    try:
        return read(size)
    except PoolTimeout as exc:
        raise TimeoutError() from exc
    except PoolError as exc:
        raise ConnectionError() from exc
