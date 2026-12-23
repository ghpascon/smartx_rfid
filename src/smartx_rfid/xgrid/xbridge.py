import asyncio
import inspect
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from fastapi.encoders import jsonable_encoder
from smartx_rfid.devices import DeviceManager

logger = logging.getLogger(__name__)

PayloadSender = Callable[[Any], Awaitable[Any]]
KeepaliveDataProvider = Callable[[], Any | Awaitable[Any]]
JobHandler = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass(slots=True)
class XbridgeConfig:
    """Optional Xbridge batching, keepalive, and retry settings for Xgrid.

    Set ``send_tags=False`` when tags will be handled through other actions;
    keepalive configuration continues to work independently.
    """

    send_tags: bool = True
    batch_limit: int = 100
    tags_batch_time: float = 3.0
    device_manager: DeviceManager | None = None
    keepalive_interval: float | None = None
    max_queue_size: int = 10_000
    loop_restart_delay: float = 1.0

    def __post_init__(self) -> None:
        if self.batch_limit < 1:
            raise ValueError("batch_limit precisa ser maior que zero")
        if self.tags_batch_time <= 0:
            raise ValueError("tags_batch_time precisa ser maior que zero")
        if self.keepalive_interval is not None and self.keepalive_interval <= 0:
            raise ValueError("keepalive_interval precisa ser maior que zero")
        if self.device_manager is not None and self.keepalive_interval is None:
            raise ValueError("keepalive_interval é obrigatório quando device_manager é configurado")
        if self.loop_restart_delay < 0:
            raise ValueError("intervalos de retry não podem ser negativos")
        if self.max_queue_size < self.batch_limit:
            raise ValueError("max_queue_size deve ser maior ou igual a batch_limit")


class Xbridge:
    """Background batching and keepalive workers bound to Xgrid send methods."""

    def __init__(
        self,
        config: XbridgeConfig,
        send_tags: PayloadSender,
        send_keepalive: PayloadSender,
        retry_delay: float = 0.5,
    ) -> None:
        self.config = config
        self.device_manager = config.device_manager
        self._send_tags = send_tags
        self._send_keepalive = send_keepalive
        self._job_handlers: dict[str, JobHandler] = {
            "config_reader": self._handle_config_reader_job,
        }
        self._retry_delay = max(0.0, retry_delay)
        self._queue: list[dict[str, Any]] = []
        self._queue_lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()
        self._queue_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._queue_started_at: float | None = None
        self._tags_task: asyncio.Task[None] | None = None
        self._keepalive_task: asyncio.Task[None] | None = None
        self._started = False
        self._closed = False
        self._start_lock = asyncio.Lock()

    async def start(self) -> None:
        async with self._start_lock:
            if self._closed:
                raise RuntimeError("Xbridge já foi encerrado")
            if self._started:
                return

            created_tasks: list[asyncio.Task[None]] = []
            try:
                tags_task = None
                if self.config.send_tags:
                    tags_task = asyncio.create_task(self._supervise(self._tags_worker, "tags"))
                    created_tasks.append(tags_task)
                keepalive_task = None
                if self.device_manager is not None and self.config.keepalive_interval is not None:
                    keepalive_task = asyncio.create_task(self._supervise(self._keepalive_worker, "keepalive"))
                    created_tasks.append(keepalive_task)
            except Exception:
                for task in created_tasks:
                    task.cancel()
                if created_tasks:
                    await asyncio.gather(*created_tasks, return_exceptions=True)
                self._tags_task = None
                self._keepalive_task = None
                self._started = False
                raise

            self._tags_task = tags_task
            self._keepalive_task = keepalive_task
            self._started = True
            logger.info(
                "Xbridge started: send_tags=%s batch_limit=%d tags_batch_time=%.1fs keepalive=%s",
                self.config.send_tags,
                self.config.batch_limit,
                self.config.tags_batch_time,
                f"every {self.config.keepalive_interval}s" if keepalive_task is not None else "disabled",
            )

    async def add_tags(self, tags: dict[str, Any] | list[dict[str, Any]]) -> int:
        if not self.config.send_tags:
            return 0
        normalized = [tags] if isinstance(tags, dict) else tags
        if not isinstance(normalized, list) or not all(isinstance(tag, dict) for tag in normalized):
            raise TypeError("tags precisa ser um dict ou uma lista de dicts")
        if not normalized:
            return 0
        normalized = self.serialize_tags(normalized)
        await self.start()

        async with self._queue_lock:
            if len(self._queue) + len(normalized) > self.config.max_queue_size:
                raise BufferError(
                    f"Fila Xbridge cheia ({self.config.max_queue_size}); payloads existentes foram preservados"
                )
            if not self._queue:
                self._queue_started_at = time.monotonic()
            self._queue.extend(normalized)
            self._queue_event.set()
        return len(normalized)

    @staticmethod
    def serialize_tags(tags: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return a detached, JSON-safe copy of tag dictionaries."""
        try:
            serialized = jsonable_encoder(tags)
            json.dumps(serialized, allow_nan=False)
        except (TypeError, ValueError, OverflowError) as exc:
            raise TypeError(f"Tags contêm valores que não podem ser serializados como JSON: {exc}") from exc

        if not isinstance(serialized, list) or not all(isinstance(tag, dict) for tag in serialized):
            raise TypeError("Após serialização, tags precisa continuar sendo uma lista de objetos")
        return serialized

    async def flush(self) -> bool:
        """Flush all currently queued tags, returning False if a send fails."""
        while True:
            async with self._queue_lock:
                if not self._queue:
                    return True
            if not await self._flush_batch():
                return False

    async def close(self, *, flush: bool = True) -> None:
        if self._closed:
            return
        logger.info("Closing Xbridge: flush=%s queued_tags=%d", flush, len(self._queue))
        self._closed = True
        self._stop_event.set()
        for task in (self._tags_task, self._keepalive_task):
            if task is not None and not task.done():
                task.cancel()
        tasks = [task for task in (self._tags_task, self._keepalive_task) if task is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if flush:
            await self.flush()

    async def _supervise(self, worker: Callable[[], Awaitable[None]], name: str) -> None:
        while not self._stop_event.is_set():
            try:
                await worker()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Xbridge %s loop encerrou inesperadamente; reiniciando", name)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=self.config.loop_restart_delay)
                except asyncio.TimeoutError:
                    pass

    async def _tags_worker(self) -> None:
        while not self._stop_event.is_set():
            await self._queue_event.wait()
            while not self._stop_event.is_set():
                async with self._queue_lock:
                    if not self._queue:
                        self._queue_event.clear()
                        self._queue_started_at = None
                        break
                    elapsed = time.monotonic() - (self._queue_started_at or time.monotonic())
                    remaining = self.config.tags_batch_time - elapsed
                    should_flush = len(self._queue) >= self.config.batch_limit or remaining <= 0
                    if not should_flush:
                        self._queue_event.clear()

                if should_flush:
                    success = await self._flush_batch()
                    if not success:
                        await self._wait_or_stop(self._retry_delay)
                    continue

                try:
                    await asyncio.wait_for(self._queue_event.wait(), timeout=max(remaining, 0.001))
                except asyncio.TimeoutError:
                    pass

    async def _flush_batch(self) -> bool:
        async with self._send_lock:
            async with self._queue_lock:
                if not self._queue:
                    return True
                count = min(self.config.batch_limit, len(self._queue))
                batch = self._queue[:count]
                del self._queue[:count]
                self._queue_started_at = time.monotonic() if self._queue else None
                if self._queue:
                    self._queue_event.set()
                else:
                    self._queue_event.clear()

            try:
                result = await self._send_tags(batch)
                if result is False:
                    raise RuntimeError("Xgrid recusou o envio do batch de tags")
                return True
            except asyncio.CancelledError:
                async with self._queue_lock:
                    self._queue = batch + self._queue
                    self._queue_started_at = self._queue_started_at or time.monotonic()
                    self._queue_event.set()
                raise
            except Exception as exc:
                logger.error(
                    "Falha ao enviar batch Xbridge; %d tags voltaram para a fila: %s: %s",
                    len(batch),
                    type(exc).__name__,
                    exc,
                )
                async with self._queue_lock:
                    self._queue = batch + self._queue
                    self._queue_started_at = self._queue_started_at or time.monotonic()
                    self._queue_event.set()
                return False

    async def _keepalive_worker(self) -> None:
        assert self.device_manager is not None
        assert self.config.keepalive_interval is not None
        while not self._stop_event.is_set():
            try:
                data = self.device_manager.get_device_info(include_config=True)
                if inspect.isawaitable(data):
                    data = await data
                result = await self._send_keepalive(data)
                if result is False:
                    raise RuntimeError("Xgrid recusou o payload de keepalive")
                await self._handle_keepalive_jobs(result)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Falha no ciclo keepalive Xbridge; o loop continuará ativo")
            await self._wait_or_stop(self.config.keepalive_interval)

    async def _wait_or_stop(self, seconds: float) -> None:
        if seconds <= 0:
            await asyncio.sleep(0)
            return
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    # JOBS
    async def _handle_keepalive_jobs(self, result: Any) -> None:
        """Dispatch keepalive jobs to the registered handler for each job type."""
        if self.device_manager is None or not isinstance(result, dict):
            return

        jobs = result.get("jobs")
        if not isinstance(jobs, list):
            return

        for job in jobs:
            if not isinstance(job, dict):
                logger.warning("Ignorando job inválido recebido no keepalive Xbridge: %r", job)
                continue
            job_type = job.get("type")
            normalized_type = job_type.strip().casefold() if isinstance(job_type, str) else ""
            handler = self._job_handlers.get(normalized_type)
            if handler is None:
                logger.warning("Nenhum handler registrado para job Xbridge do tipo %r", job_type)
                continue

            try:
                await handler(job)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.exception("Falha ao processar job Xbridge do tipo %r: %s", job_type, e)

    async def _handle_config_reader_job(self, job: dict[str, Any]) -> None:
        """Merge and apply a reader configuration job to its matching device."""
        if not self.device_manager:
            logger.warning("Job config_reader ignorado: DeviceManager não configurado")
            return

        serial_number = job.get("serial_number")
        data = job.get("data")
        device_name = self.device_manager.get_device_name_by_serial(serial_number)
        success, error = await self.device_manager.update_device_config(device_name, data)
        if not success:
            logger.error("Job config_reader falhou no device %r: %s", device_name, error)
        else:
            logger.info("Job config_reader aplicado ao device %r (serial=%s)", device_name, serial_number)
