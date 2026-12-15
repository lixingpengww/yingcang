"""Lightweight JSON-RPC 2.0 MCP server endpoint for AI assistants (Claude / Cursor / Antigravity)."""
from __future__ import annotations

import json
import time

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "yingcang-mcp", "version": "1.2.0"}

TOOLS = [
    {
        "name": "yingcang_check_library",
        "description": "Check whether a movie or TV series already exists in the user's personal NAS library.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Movie or TV title keyword to match against NAS folders"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "yingcang_search_media",
        "description": "Start a multi-source search across cloud drives, PanSou, Torznab/RSS, and public indexes (search only; never starts downloads).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Movie or TV title (optionally include year)"},
                "wait_seconds": {"type": "integer", "description": "Seconds to wait for initial results (0-8, default 3)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "yingcang_get_search_results",
        "description": "Fetch current status and top candidates for an existing search_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "search_id": {"type": "string", "description": "Search ID returned by yingcang_search_media"},
                "limit": {"type": "integer", "description": "Max candidates to return (default 15, max 40)"},
            },
            "required": ["search_id"],
        },
    },
    {
        "name": "yingcang_list_jobs",
        "description": "List active and recent download / NAS transfer jobs with progress and speed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "Optional filter: all | active | complete | failed"},
            },
        },
    },
    {
        "name": "yingcang_watchlist",
        "description": "List the user's watchlist items, or add a new movie/TV item to the watchlist for periodic source radar.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "add"], "description": "Operation: list or add"},
                "title": {"type": "string", "description": "Title to add (required when action='add')"},
                "year": {"type": "string", "description": "Optional 4-digit release year"},
                "media_type": {"type": "string", "enum": ["movie", "tv"], "description": "movie or tv"},
            },
            "required": ["action"],
        },
    },
]


def _rpc_ok(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_err(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": str(message)}}


def _tool_result(data, is_error=False):
    text = json.dumps(data, ensure_ascii=False, indent=2) if not isinstance(data, str) else data
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def handle_mcp_request(payload: dict, hooks: dict) -> dict:
    """Process one JSON-RPC 2.0 MCP message using injected backend callables."""
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return _rpc_err(None, -32600, "Invalid JSON-RPC 2.0 request")
    req_id = payload.get("id")
    method = str(payload.get("method") or "")
    params = payload.get("params") or {}

    if method == "initialize":
        return _rpc_ok(req_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        })
    if method in {"notifications/initialized", "ping"}:
        return _rpc_ok(req_id, {})
    if method == "tools/list":
        return _rpc_ok(req_id, {"tools": TOOLS})
    if method != "tools/call":
        return _rpc_err(req_id, -32601, f"Unknown method: {method}")

    name = str(params.get("name") or "")
    args = params.get("arguments") or {}
    if not isinstance(args, dict):
        return _rpc_err(req_id, -32602, "Tool arguments must be an object")

    try:
        if name == "yingcang_check_library":
            query = str(args.get("query") or "").strip()
            if not query:
                return _rpc_ok(req_id, _tool_result({"error": "query is required"}, is_error=True))
            matches = hooks["check_library"](query)
            return _rpc_ok(req_id, _tool_result({"query": query, "in_library": bool(matches), "matches": matches[:20]}))

        if name == "yingcang_search_media":
            query = str(args.get("query") or "").strip()[:100]
            if not query:
                return _rpc_ok(req_id, _tool_result({"error": "query is required"}, is_error=True))
            sid = hooks["create_search"](query)
            wait_s = min(max(int(args.get("wait_seconds", 3) or 0), 0), 8)
            deadline = time.monotonic() + wait_s
            snap = hooks["search_snapshot"](sid)
            while snap and snap.get("status") == "searching" and time.monotonic() < deadline:
                time.sleep(0.5)
                snap = hooks["search_snapshot"](sid)
            cands = (snap or {}).get("candidates", [])[:15]
            summary = [
                {
                    "title": c.get("filename"),
                    "provider": c.get("provider_name") or c.get("provider"),
                    "kind": c.get("kind"),
                    "size": c.get("total_size") or c.get("size"),
                    "quality": c.get("quality"),
                    "seeders": c.get("seeders"),
                    "source": c.get("source"),
                }
                for c in cands
            ]
            return _rpc_ok(req_id, _tool_result({
                "search_id": sid,
                "status": (snap or {}).get("status"),
                "stage": (snap or {}).get("stage"),
                "total_candidates": len((snap or {}).get("candidates", [])),
                "top_candidates": summary,
            }))

        if name == "yingcang_get_search_results":
            sid = str(args.get("search_id") or "").strip()
            limit = min(max(int(args.get("limit", 15) or 15), 1), 40)
            snap = hooks["search_snapshot"](sid)
            if not snap:
                return _rpc_ok(req_id, _tool_result({"error": "search_id not found or expired"}, is_error=True))
            cands = [
                {
                    "title": c.get("filename"),
                    "provider": c.get("provider_name") or c.get("provider"),
                    "kind": c.get("kind"),
                    "size": c.get("total_size") or c.get("size"),
                    "quality": c.get("quality"),
                    "seeders": c.get("seeders"),
                    "source": c.get("source"),
                }
                for c in snap.get("candidates", [])[:limit]
            ]
            return _rpc_ok(req_id, _tool_result({
                "search_id": sid,
                "status": snap.get("status"),
                "stage": snap.get("stage"),
                "total_candidates": len(snap.get("candidates", [])),
                "candidates": cands,
            }))

        if name == "yingcang_list_jobs":
            status_filter = str(args.get("status") or "all").strip().lower()
            items = hooks["list_jobs"]()
            if status_filter == "active":
                items = [j for j in items if j.get("status") not in {"complete", "failed", "cancelled"}]
            elif status_filter in {"complete", "failed", "cancelled"}:
                items = [j for j in items if j.get("status") == status_filter]
            brief = [
                {
                    "id": j.get("id"),
                    "title": j.get("batch_title") or j.get("title"),
                    "filename": j.get("filename"),
                    "status": j.get("status"),
                    "progress": j.get("progress"),
                    "speed": j.get("speed"),
                    "destination": j.get("destination"),
                }
                for j in items[:30]
            ]
            return _rpc_ok(req_id, _tool_result({"count": len(brief), "jobs": brief}))

        if name == "yingcang_watchlist":
            action = str(args.get("action") or "list").strip().lower()
            if action == "add":
                title = str(args.get("title") or "").strip()
                if not title:
                    return _rpc_ok(req_id, _tool_result({"error": "title is required"}, is_error=True))
                item, reused = hooks["add_watchlist"]({
                    "title": title,
                    "year": str(args.get("year") or "").strip(),
                    "media_type": "tv" if args.get("media_type") == "tv" else "movie",
                })
                return _rpc_ok(req_id, _tool_result({"reused": reused, "item": {"id": item["id"], "title": item["title"], "year": item["year"], "state": item["state"]}}))
            items = hooks["list_watchlist"]()
            brief = [
                {"id": i["id"], "title": i["title"], "year": i["year"], "media_type": i["media_type"], "state": i["state"], "has_follow": bool(i.get("share_url"))}
                for i in items[:40]
            ]
            return _rpc_ok(req_id, _tool_result({"count": len(brief), "items": brief}))

        return _rpc_err(req_id, -32602, f"Unknown tool: {name}")
    except Exception as exc:
        return _rpc_ok(req_id, _tool_result({"error": str(exc)}, is_error=True))
