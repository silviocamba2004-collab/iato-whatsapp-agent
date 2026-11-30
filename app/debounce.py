"""Agrupa mensagens seguidas do mesmo número antes de responder.

Cada mensagem nova reinicia o temporizador desse número. Quando passam DEBOUNCE_SECONDS sem
mensagens novas, o lote é processado. Um lock por número garante que nunca há duas respostas
em paralelo para a mesma conversa: o que chegar durante o processamento forma o lote seguinte.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Awaitable, Callable, Generic, TypeVar

log = logging.getLogger("iato.debounce")
T = TypeVar("T")


class Debouncer(Generic[T]):
    def __init__(self, delay: float, handler: Callable[[str, list[T]], Awaitable[None]]):
        self.delay = delay
        self.handler = handler
        self.buffers: dict[str, list[T]] = defaultdict(list)
        self.timers: dict[str, asyncio.Task] = {}
        self.locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def push(self, key: str, item: T) -> None:
        self.buffers[key].append(item)
        timer = self.timers.get(key)
        if timer and not timer.done():
            timer.cancel()  # só cancela temporizadores ainda em espera (ver _fire)
        self.timers[key] = asyncio.create_task(self._fire(key))

    async def _fire(self, key: str) -> None:
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            return
        # A partir daqui já não pode ser cancelado por push(): sai do registo de temporizadores
        if self.timers.get(key) is asyncio.current_task():
            del self.timers[key]
        async with self.locks[key]:
            items = self.buffers.pop(key, [])
            if not items:
                return
            try:
                await self.handler(key, items)
            except Exception:
                log.exception("Erro ao processar lote de %s", key)

    async def drain(self) -> None:
        """Espera que todos os lotes pendentes terminem (testes e encerramento)."""
        while self.timers or any(l.locked() for l in self.locks.values()):
            await asyncio.sleep(0.01)
