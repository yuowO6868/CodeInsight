"""FastAPI 应用：路由接线与错误归一。

各路由模块只做查询与组装；一切失败经 `errors.install_error_handlers`
归一成契约 §0.3 的唯一错误形状。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from codeinsight import __version__
from codeinsight.api.auto_index import auto_index_loop, reset_auto_index_state
from codeinsight.api.code import router as code_router
from codeinsight.api.cognition import router as cognition_router
from codeinsight.api.conversations import router as conversations_router
from codeinsight.api.errors import install_error_handlers
from codeinsight.api.executions import router as executions_router
from codeinsight.api.health import router as health_router
from codeinsight.api.insights import router as insights_router
from codeinsight.api.knowledge import router as knowledge_router
from codeinsight.api.learning import router as learning_router
from codeinsight.api.local import router as local_router
from codeinsight.api.overview import router as overview_router
from codeinsight.api.projects import router as projects_router
from codeinsight.api.query import router as query_router
from codeinsight.api.relocation import recover_relocations
from codeinsight.api.settings import router as settings_router
from codeinsight.api.structure import router as structure_router
from codeinsight.api.web import router as web_router
from codeinsight.config import settings
from codeinsight.runtime_version import runtime_status
from codeinsight.storage.conversations import ConversationRepository
from codeinsight.storage.sqlite import db_path, ensure_schema, open_sqlite


@asynccontextmanager
async def lifespan(app: FastAPI):
    path = db_path(settings.data_dir)
    reset_auto_index_state()
    if path.exists():
        ensure_schema(path)
        with open_sqlite(path, row_factory=True) as conn:
            recover_relocations(conn)
            repository = ConversationRepository(conn)
            repository.backfill()
            repository.recover()
            from codeinsight.execution.orchestrator import recover_executions

            recover_executions(conn)
    task = None
    if settings.auto_index_interval_s > 0:
        task = asyncio.create_task(auto_index_loop())
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


def create_app() -> FastAPI:
    app = FastAPI(
        lifespan=lifespan,
        title="CodeInsight",
        version=__version__,
        description="基于持续项目认知的智能代码理解与知识探索 Agent",
    )
    app.include_router(health_router)
    app.include_router(local_router)
    app.include_router(projects_router)
    app.include_router(overview_router)
    app.include_router(knowledge_router)
    app.include_router(learning_router)
    app.include_router(code_router)
    app.include_router(conversations_router)
    app.include_router(insights_router)
    app.include_router(structure_router)
    app.include_router(query_router)
    app.include_router(executions_router)
    app.include_router(settings_router)
    app.include_router(web_router)
    app.include_router(cognition_router)

    @app.get("/")
    def root() -> dict[str, str | bool]:
        return {
            "name": "CodeInsight",
            "version": __version__,
            "data_dir": str(settings.data_dir),
            **runtime_status(),
        }

    install_error_handlers(app)
    return app


app = create_app()
