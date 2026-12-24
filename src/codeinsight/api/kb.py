"""知识库 API 共用的数据库连接与统一服务装配。"""

from __future__ import annotations

import sqlite3

from codeinsight.cognitive.concepts.learning_models import KnowledgeError
from codeinsight.cognitive.concepts.library import LearningLibrary
from codeinsight.cognitive.concepts.library_loader import get_learning_library
from codeinsight.cognitive.knowledge.service import KnowledgeHub
from codeinsight.config import settings
from codeinsight.storage.sqlite import db_path, ensure_schema, open_sqlite


def open_knowledge_conn() -> sqlite3.Connection:
    path = db_path(settings.data_dir)
    ensure_schema(path)
    return open_sqlite(path, row_factory=True)


def library_or_none() -> LearningLibrary | None:
    try:
        return get_learning_library()
    except KnowledgeError:
        return None


def hub_for(conn: sqlite3.Connection, library: LearningLibrary | None = None) -> KnowledgeHub:
    return KnowledgeHub(conn, library=library if library is not None else library_or_none())


def open_hub() -> tuple[sqlite3.Connection, KnowledgeHub]:
    conn = open_knowledge_conn()
    return conn, hub_for(conn)
