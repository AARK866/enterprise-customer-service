"""Knowledge versions, publishing, chunk management and retrieval preview."""
from datetime import date
from typing import Annotated, Literal
from unicodedata import category as unicode_category

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from app.core.security import SecurityContext, get_security_context
from app.rag.semantic_search import SearchMode, search
from app.rag.embeddings import EmbeddingError
from app.services import embedding_service as embeddings
from app.services.citation_service import citation_source
from app.services import knowledge_service as service

router=APIRouter()
Slug=Annotated[str,Field(min_length=1,max_length=80,pattern=r"^[a-z0-9][a-z0-9_-]*$")]
Keyword=Annotated[str,Field(min_length=1,max_length=40)]
Status=Literal["draft","active","inactive"]


class KnowledgeImport(BaseModel):
    document_key: Slug
    category: Slug
    product_type: Slug = "all"
    title: str = Field(min_length=1,max_length=160)
    version: str = Field(min_length=1,max_length=40,pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    effective_from: date
    content: str = Field(min_length=1,max_length=20000)
    keywords: list[Keyword] = Field(default_factory=list,max_length=30)
    source_name: str | None = Field(default=None,max_length=120)

    @field_validator("title","content")
    @classmethod
    def valid_text(cls,value):
        value=value.strip()
        if not value or any(unicode_category(c)=="Cc" and c not in "\n\r\t" for c in value):
            raise ValueError("请输入有效纯文本")
        return value

    @field_validator("keywords")
    @classmethod
    def clean_keywords(cls,values):
        out=[]
        for value in values:
            value=value.strip()
            if not value or any(unicode_category(c)=="Cc" for c in value):
                raise ValueError("关键词不能为空或包含控制字符")
            if value.casefold() not in {x.casefold() for x in out}:
                out.append(value)
        return out

    @field_validator("source_name")
    @classmethod
    def safe_source_name(cls,value):
        if value is None:
            return value
        if (not value.strip() or "/" in value or "\\" in value or ":" in value
                or any(unicode_category(c)=="Cc" for c in value)
                or not value.lower().endswith((".txt",".md"))):
            raise ValueError("仅支持 TXT/Markdown 文件名，不允许路径")
        return value


class KnowledgeStatusChange(BaseModel):
    expected_status: Status
    status: Status
    reason: str = Field(min_length=1,max_length=500)

    @field_validator("reason")
    @classmethod
    def valid_reason(cls,value):
        if not value.strip():
            raise ValueError("请填写变更原因")
        return value.strip()


def _run(operation,ctx,*args,**kwargs):
    try:
        return operation(ctx,*args,**kwargs)
    except PermissionError as e:
        raise HTTPException(403,str(e)) from e
    except LookupError as e:
        raise HTTPException(404,str(e)) from e
    except service.KnowledgeConflict as e:
        raise HTTPException(409,str(e)) from e
    except EmbeddingError as e:
        raise HTTPException(503,str(e)) from e


@router.get("/knowledge")
def list_knowledge(status: Status | None=None, category: Slug | None=None,
                   document_key: str | None=Query(None,max_length=80), limit: int=Query(100,ge=1,le=200),
                   offset: int=Query(0,ge=0), ctx: SecurityContext=Depends(get_security_context)):
    """Staff see history; customers see only already-published, effective material."""
    return _run(service.list_documents,ctx,status,category,document_key,limit,offset)


@router.get("/knowledge/search")
def search_knowledge(q: str=Query(min_length=1,max_length=2000), category: Slug | None=None,
                     product_type: Slug | None=None, top_n: int=Query(5,ge=1,le=20),
                     mode: SearchMode | None=None, rerank: bool=False,
                     ctx: SecurityContext=Depends(get_security_context)):
    _run(service.require_read,ctx)
    return search(q,category,product_type,top_n,tenant_id=ctx.tenant_id,mode=mode,rerank=rerank)


@router.post("/knowledge",status_code=201)
def import_knowledge(body: KnowledgeImport,ctx: SecurityContext=Depends(get_security_context)):
    return _run(service.create_draft,ctx,body)


@router.patch("/knowledge/{knowledge_id}/status")
def update_knowledge_status(knowledge_id: str,body: KnowledgeStatusChange,
                            ctx: SecurityContext=Depends(get_security_context)):
    return _run(service.change_status,ctx,knowledge_id,body.expected_status,body.status,body.reason)

class ReindexRequest(BaseModel):
    reason: str = Field(min_length=1,max_length=500)

    @field_validator("reason")
    @classmethod
    def valid_reason(cls,value):
        if not value.strip():
            raise ValueError("请填写重建原因")
        return value.strip()


@router.get("/knowledge/{knowledge_id}/chunks")
def knowledge_chunks(knowledge_id: str,ctx: SecurityContext=Depends(get_security_context)):
    return _run(service.list_chunks,ctx,knowledge_id)


@router.post("/knowledge/{knowledge_id}/reindex")
def reindex_knowledge(knowledge_id: str,body: ReindexRequest,
                      ctx: SecurityContext=Depends(get_security_context)):
    return _run(service.reindex_document,ctx,knowledge_id,body.reason)

class EmbeddingBuild(ReindexRequest):
    force: bool = False
    confirm_external: bool = False


@router.get("/knowledge/{knowledge_id}/embeddings")
def embedding_status(knowledge_id: str,ctx: SecurityContext=Depends(get_security_context)):
    return _run(embeddings.index_status,ctx,knowledge_id)


@router.post("/knowledge/{knowledge_id}/embeddings")
def build_embeddings(knowledge_id: str,body: EmbeddingBuild,
                     ctx: SecurityContext=Depends(get_security_context)):
    return _run(embeddings.build_index,ctx,knowledge_id,body.reason,
                force=body.force,confirm_external=body.confirm_external)

@router.get("/knowledge/{knowledge_id}/citation")
def read_citation(knowledge_id: str, chunk_id: str=Query(min_length=1,max_length=200),
                  start_offset: int=Query(ge=0), end_offset: int=Query(ge=1),
                  ctx: SecurityContext=Depends(get_security_context)):
    return _run(citation_source,ctx,knowledge_id,chunk_id,start_offset,end_offset)
