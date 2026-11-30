"""Serialize CRM inference requests without changing the shared model service."""
import asyncio
from contextlib import asynccontextmanager
import httpx

lock=asyncio.Lock()

@asynccontextmanager
async def client(**kwargs):
    async with lock:
        async with httpx.AsyncClient(**kwargs) as session:
            yield session
