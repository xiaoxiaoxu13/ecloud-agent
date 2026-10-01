"""RAG 模块 —— 当前为**契约完整的基线实现**，C 同学负责替换检索与生成。

⚠️ C 的施工边界：
- 你可以随意重写本文件（或拆成 app/services/rag/ 子包，只需保证
  `from app.services.rag import query` 依然可用）。
- **返回值字段名/类型不得变**（见 docs/contract.md）。
- 工具名只能用：rag_rewrite / rag_retrieve / rag_rerank / rag_generate / mm_parse。

当前基线（让 Day1 全链路能真跑）：
1. 读取 data/docs 下的 .md/.txt，按标题+段落切块（带 chunk_id / page 占位）
2. 关键词打分召回（jieba 分词可用则用，否则中文 bigram），返回 score
3. 用最相关句子拼答案，并输出 citations（引用溯源，赛题可解释性要求）
C 之后把第 2 步换成向量检索 + 重排，并把 tool 名补上 rag_rerank 即可。
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

from app.core.config import settings
from app.core.logging_setup import get_logger

logger = get_logger(__name__)

try:  # jieba 可选依赖
    import jieba  # type: ignore

    jieba.setLogLevel(60)
    _HAS_JIEBA = True
except Exception:  # pragma: no cover
    _HAS_JIEBA = False

_STOPWORDS = set("的了吗呢和与及或是在有为对从到请问一下多少什么怎么如何啊嗯")


def _tokenize(text: str) -> List[str]:
    if _HAS_JIEBA:
        return [t for t in jieba.lcut(text) if t.strip() and t not in _STOPWORDS]
    # 退化为中文 bigram + 英文单词
    words = re.findall(r"[A-Za-z0-9]+", text.lower())
    chars = re.sub(r"[^\u4e00-\u9fff]", "", text)
    words += [chars[i:i + 2] for i in range(len(chars) - 1)]
    return [w for w in words if w not in _STOPWORDS]


def _load_chunks() -> List[Dict[str, Any]]:
    """把 data/docs 下的文档切成块。C 之后改为读向量库。"""
    docs_dir = Path(settings.docs_dir)
    chunks: List[Dict[str, Any]] = []
    if not docs_dir.exists():
        return chunks

    for path in sorted(docs_dir.rglob("*")):
        if path.suffix.lower() not in {".md", ".markdown", ".txt"}:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        blocks: List[Tuple[str, str]] = []
        current_title = path.stem
        buffer: List[str] = []

        def flush() -> None:
            if buffer:
                body = "\n".join(buffer).strip()
                if body:
                    blocks.append((current_title, body))
                buffer.clear()

        for line in text.splitlines():
            if line.startswith("#"):
                flush()
                current_title = line.lstrip("#").strip() or current_title
            elif not line.strip():
                flush()
            else:
                buffer.append(line)
        flush()

        for idx, (title, body) in enumerate(blocks):
            for sub_idx, piece in enumerate(_split_long(body)):
                chunks.append({
                    "doc_id": path.stem,
                    "chunk_id": f"{path.stem}#{idx}-{sub_idx}",
                    "title": title,
                    "source": str(path.relative_to(settings.docs_dir)),
                    "page": idx + 1,          # markdown 没有真页码，用块序号占位
                    "content": piece,
                })
    return chunks


def _split_long(text: str, size: int = 320) -> List[str]:
    if len(text) <= size:
        return [text]
    sentences = re.split(r"(?<=[。！？；\n])", text)
    out, buf = [], ""
    for s in sentences:
        if len(buf) + len(s) > size and buf:
            out.append(buf.strip())
            buf = s
        else:
            buf += s
    if buf.strip():
        out.append(buf.strip())
    return out


def _score(query_tokens: List[str], content: str, title: str = "") -> float:
    """关键词覆盖率打分；标题命中额外加权（章节标题往往就是问题意图）。"""
    if not query_tokens:
        return 0.0
    unique = set(query_tokens)
    content_lower = content.lower()
    hits = sum(1 for t in unique if t.lower() in content_lower)
    base = hits / max(1, len(unique))

    if title:
        title_lower = title.lower()
        title_hits = sum(1 for t in unique if t.lower() in title_lower)
        base += 0.45 * (title_hits / max(1, len(unique)))

    length_penalty = min(1.0, 200 / max(1, len(content)))
    return round(min(1.0, base * (0.7 + 0.3 * length_penalty)), 4)


async def query(question: str, trace, **kwargs) -> Dict[str, Any]:
    """契约见 docs/contract.md —— 字段名/类型固定，不得抛异常给上层。"""
    import time

    started = time.time()
    try:
        top_k = int(kwargs.get("top_k") or settings.top_k)

        with trace.step("rag_rewrite", {"question": question}) as s:
            tokens = _tokenize(question)
            s["output"] = {"tokens": tokens[:15], "has_jieba": _HAS_JIEBA}

        with trace.step("rag_retrieve", {"tokens": tokens[:15], "top_k": top_k}) as s:
            chunks = _load_chunks()
            scored = [
                {**c, "score": _score(tokens, c["content"], c.get("title", ""))}
                for c in chunks
            ]
            scored = [c for c in scored if c["score"] > 0]
            scored.sort(key=lambda c: c["score"], reverse=True)
            top = scored[:top_k]
            s["output"] = {
                "candidates": len(chunks),
                "hit": len(top),
                "top_scores": [c["score"] for c in top],
            }

        if not top:
            return {
                "answer": "知识库里没有找到与该问题相关的内容。",
                "retrieved_docs": [],
                "citations": [],
                "retrieval": {
                    "query_rewritten": question,
                    "mode": "keyword-fallback(jieba)" if _HAS_JIEBA else "keyword-fallback(bigram)",
                    "top_k": top_k,
                    "took_ms": int((time.time() - started) * 1000),
                },
                "confidence": 0.1,
                "need_clarification": False,
                "clarification_question": None,
                "error": None,
            }

        with trace.step("rag_generate", {"top_k": len(top)}) as s:
            # 答案主体用"上下文窗口"（步骤列表/问答对要完整），引用溯源用"精炼片段"
            contexts = [_answer_context(d["content"], tokens) for d in top]
            quotes = [_best_sentence(d["content"], tokens) for d in top]
            ranked = sorted(
                ((_score(tokens, ctx, top[i].get("title", "")), i + 1, ctx)
                 for i, ctx in enumerate(contexts)),
                reverse=True,
            )
            answer = _compose_answer(ranked)
            s["output"] = answer[:200]

        citations = [
            {
                "id": i + 1,
                "doc_id": d["doc_id"],
                "title": d.get("title"),
                "source": d.get("source"),
                "page": d.get("page"),
                "quote": quotes[i],
            }
            for i, d in enumerate(top)
        ]
        top_conf = top[0]["score"] if top else 0.0
        return {
            "answer": answer,
            "retrieved_docs": [
                {
                    "doc_id": d["doc_id"],
                    "chunk_id": d["chunk_id"],
                    "title": d.get("title"),
                    "source": d.get("source"),
                    "page": d.get("page"),
                    "score": d["score"],
                    "rerank_score": None,
                    "content": d["content"],
                    "highlight": [quotes[i]],
                }
                for i, d in enumerate(top)
            ],
            "citations": citations,
            "retrieval": {
                "query_rewritten": question,
                "mode": "keyword-fallback(jieba)" if _HAS_JIEBA else "keyword-fallback(bigram)",
                "top_k": top_k,
                "rerank_model": None,
                "took_ms": int((time.time() - started) * 1000),
            },
            "confidence": min(0.9, 0.4 + top_conf),
            "need_clarification": False,
            "clarification_question": None,
            "error": None,
        }
    except Exception as e:
        logger.exception("rag 执行异常")
        return {
            "answer": f"RAG 处理失败：{e}",
            "retrieved_docs": [],
            "citations": [],
            "retrieval": None,
            "confidence": 0.0,
            "need_clarification": False,
            "clarification_question": None,
            "error": f"{type(e).__name__}: {e}",
        }


def _split_sentences(content: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[。！？；])", content) if s.strip()]


def _best_sentence(content: str, tokens: List[str]) -> str:
    """引用溯源用的精炼片段（短）。"""
    return _best_window(content, tokens, max_sentences=1, max_chars=200)


def _answer_context(content: str, tokens: List[str]) -> str:
    """答案主体用的上下文（可以长一些，保证步骤/问答对的完整性）。"""
    return _best_window(content, tokens, max_sentences=5, max_chars=300)


def _best_window(content: str, tokens: List[str],
                 max_sentences: int = 4, max_chars: int = 400) -> str:
    """挑出最相关的**一段**内容，而不是孤立一句。

    为什么不能只取单句：像"报销流程要走哪几步""发票丢了怎么处理"这类问题，
    答案分散在步骤列表 / 问答对里，只截一句会答非所问。
    - 短的结构化片段（步骤、条目、问答对）→ 整段给出
    - 长片段 → 滑窗找最相关的连续两句
    """
    sentences = _split_sentences(content)
    if not sentences:
        return content[:max_chars]
    if len(sentences) <= max_sentences and len(content) <= max_chars:
        return content[:max_chars]
    if len(sentences) <= 2:
        return "".join(sentences)[:max_chars]

    best_start, best_score = 0, -1.0
    window = 2
    for i in range(len(sentences) - window + 1):
        candidate = "".join(sentences[i:i + window])
        score = _score(tokens, candidate)
        if score > best_score:
            best_start, best_score = i, score
    return "".join(sentences[best_start:best_start + window])[:max_chars]


def _compose_answer(ranked: List[Tuple[float, int, str]]) -> str:
    """ranked: [(句分, 引用编号, 句子)]；只引用最相关的 3 句，编号与 citations 对齐。"""
    chosen = ranked[:3]
    if not chosen:
        return "知识库里没有找到与该问题相关的内容。"
    lines = [f"[{idx}] {sent}" for _, idx, sent in chosen]
    return "根据知识库检索：\n" + "\n".join(lines)
