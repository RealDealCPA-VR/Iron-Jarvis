"""Stateless FastAPI ``APIRoute`` template cache for ``create_app()``.

``create_app()`` registers ~940 endpoints on every daemon boot and every
test that builds an app. Profiling showed ~1,050 ms of each ``create_app()``
was spent inside ``fastapi.routing._populate_api_route_state`` rebuilding
identical Pydantic ``TypeAdapter`` / ``ModelField`` schemas, ``Dependant``
parameter lists, and compiled path regexes for the exact same route closure
code objects.

``CachedAPIRoute`` caches ONLY stateless, immutable schema metadata keyed by
``endpoint.__code__`` and the route declaration options — NEVER holding a
reference to any ``endpoint`` closure, ``FastAPI`` app, ``d`` deps namespace,
or ``Platform`` instance (so dropped platforms and engines are still freed
immediately).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from fastapi import params
from fastapi.datastructures import Default, DefaultPlaceholder
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, generate_unique_id, request_response
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute


def _freeze(val: Any) -> Any:
    """Return a hashable cache-key token, or None if not safely cacheable."""
    if val is None or isinstance(val, (bool, int, float, str, bytes, type)):
        return val
    if isinstance(val, DefaultPlaceholder):
        inner = _freeze(val.value)
        return ("__default__", inner) if inner is not _UNHASHABLE else _UNHASHABLE
    if isinstance(val, (list, tuple, set, frozenset)):
        items = tuple(_freeze(x) for x in val)
        if any(x is _UNHASHABLE for x in items):
            return _UNHASHABLE
        return (type(val).__name__, items)
    try:
        hash(val)
        return val
    except TypeError:
        return _UNHASHABLE


_UNHASHABLE = object()


def _strip_dependant(dep: Dependant) -> Dependant:
    """Copy a Dependant with ``call=None`` so no closure/platform is retained."""
    return Dependant(
        path_params=list(dep.path_params),
        query_params=list(dep.query_params),
        header_params=list(dep.header_params),
        cookie_params=list(dep.cookie_params),
        body_params=list(dep.body_params),
        dependencies=[],
        name=dep.name,
        call=None,
        request_param_name=dep.request_param_name,
        websocket_param_name=dep.websocket_param_name,
        http_connection_param_name=dep.http_connection_param_name,
        response_param_name=dep.response_param_name,
        background_tasks_param_name=dep.background_tasks_param_name,
        security_scopes_param_name=dep.security_scopes_param_name,
        own_oauth_scopes=list(dep.own_oauth_scopes) if dep.own_oauth_scopes else None,
        parent_oauth_scopes=list(dep.parent_oauth_scopes) if dep.parent_oauth_scopes else None,
        use_cache=dep.use_cache,
        path=dep.path,
        scope=dep.scope,
    )


def _clone_dependant(tpl: Dependant, call: Callable[..., Any] | None) -> Dependant:
    """Instantiate a fresh Dependant bound to *call* reusing immutable ModelFields."""
    return Dependant(
        path_params=tpl.path_params,
        query_params=tpl.query_params,
        header_params=tpl.header_params,
        cookie_params=tpl.cookie_params,
        body_params=tpl.body_params,
        dependencies=[],
        name=tpl.name,
        call=call,
        request_param_name=tpl.request_param_name,
        websocket_param_name=tpl.websocket_param_name,
        http_connection_param_name=tpl.http_connection_param_name,
        response_param_name=tpl.response_param_name,
        background_tasks_param_name=tpl.background_tasks_param_name,
        security_scopes_param_name=tpl.security_scopes_param_name,
        own_oauth_scopes=tpl.own_oauth_scopes,
        parent_oauth_scopes=tpl.parent_oauth_scopes,
        use_cache=tpl.use_cache,
        path=tpl.path,
        scope=tpl.scope,
    )


@dataclass(frozen=True)
class _RouteTemplate:
    path: str
    stream_item_type: Any
    response_model: Any
    summary: str | None
    response_description: str
    deprecated: bool | None
    operation_id: str | None
    response_model_include: Any
    response_model_exclude: Any
    response_model_by_alias: bool
    response_model_exclude_unset: bool
    response_model_exclude_defaults: bool
    response_model_exclude_none: bool
    include_in_schema: bool
    response_class: Any
    generate_unique_id_function: Any
    strict_content_type: Any
    tags: tuple[Any, ...]
    name: str
    path_regex: Any
    path_format: str
    param_convertors: dict[str, Any]
    methods: frozenset[str]
    unique_id: str
    status_code: int | None
    response_field: Any
    stream_item_field: Any
    description: str
    dependant: Dependant
    flat_dependant: Dependant
    flat_has_call: bool
    embed_body_fields: bool
    body_field: Any
    is_sse_stream: bool
    is_json_stream: bool


_CACHE_LOCK = threading.Lock()
_TEMPLATES: dict[tuple[Any, ...], _RouteTemplate] = {}


def cache_stats() -> dict[str, int]:
    """Current cached template count (for diagnostics and tests)."""
    with _CACHE_LOCK:
        return {"templates": len(_TEMPLATES)}


def clear_cache() -> None:
    """Drop all cached templates (tests only)."""
    with _CACHE_LOCK:
        _TEMPLATES.clear()


class CachedAPIRoute(APIRoute):
    """APIRoute subclass that reuses stateless schema/dependant templates per code object."""

    def __init__(
        self,
        path: str,
        endpoint: Callable[..., Any],
        *,
        response_model: Any = Default(None),
        status_code: int | None = None,
        tags: list[str | Enum] | None = None,
        dependencies: Sequence[params.Depends] | None = None,
        summary: str | None = None,
        description: str | None = None,
        response_description: str = "Successful Response",
        responses: dict[int | str, dict[str, Any]] | None = None,
        deprecated: bool | None = None,
        name: str | None = None,
        methods: set[str] | list[str] | None = None,
        operation_id: str | None = None,
        response_model_include: Any = None,
        response_model_exclude: Any = None,
        response_model_by_alias: bool = True,
        response_model_exclude_unset: bool = False,
        response_model_exclude_defaults: bool = False,
        response_model_exclude_none: bool = False,
        include_in_schema: bool = True,
        response_class: type[Response] | DefaultPlaceholder = Default(JSONResponse),
        dependency_overrides_provider: Any | None = None,
        callbacks: list[BaseRoute] | None = None,
        openapi_extra: dict[str, Any] | None = None,
        generate_unique_id_function: Callable[["APIRoute"], str]
        | DefaultPlaceholder = Default(generate_unique_id),
        strict_content_type: bool | DefaultPlaceholder = Default(True),
    ) -> None:
        code = getattr(endpoint, "__code__", None)
        cache_key: tuple[Any, ...] | None = None
        if (
            code is not None
            and not dependencies
            and not responses
            and not callbacks
            and openapi_extra is None
        ):
            norm_methods = tuple(sorted(m.upper() for m in (methods or ["GET"])))
            raw_key = (
                path,
                norm_methods,
                code,
                getattr(endpoint, "__name__", None),
                getattr(endpoint, "__doc__", None),
                _freeze(response_model),
                status_code,
                _freeze(tags),
                summary,
                description,
                response_description,
                deprecated,
                name,
                operation_id,
                _freeze(response_model_include),
                _freeze(response_model_exclude),
                response_model_by_alias,
                response_model_exclude_unset,
                response_model_exclude_defaults,
                response_model_exclude_none,
                include_in_schema,
                _freeze(response_class),
                _freeze(generate_unique_id_function),
                _freeze(strict_content_type),
            )
            if _UNHASHABLE not in raw_key:
                cache_key = raw_key

        if cache_key is not None:
            with _CACHE_LOCK:
                tpl = _TEMPLATES.get(cache_key)
            if tpl is not None:
                self.path = tpl.path
                self.endpoint = endpoint
                self.stream_item_type = tpl.stream_item_type
                self.response_model = tpl.response_model
                self.summary = tpl.summary
                self.response_description = tpl.response_description
                self.deprecated = tpl.deprecated
                self.operation_id = tpl.operation_id
                self.response_model_include = tpl.response_model_include
                self.response_model_exclude = tpl.response_model_exclude
                self.response_model_by_alias = tpl.response_model_by_alias
                self.response_model_exclude_unset = tpl.response_model_exclude_unset
                self.response_model_exclude_defaults = tpl.response_model_exclude_defaults
                self.response_model_exclude_none = tpl.response_model_exclude_none
                self.include_in_schema = tpl.include_in_schema
                self.response_class = tpl.response_class
                self.dependency_overrides_provider = dependency_overrides_provider
                self.callbacks = list(callbacks) if callbacks is not None else None
                self.openapi_extra = None
                self.generate_unique_id_function = tpl.generate_unique_id_function
                self.strict_content_type = tpl.strict_content_type
                self.tags = list(tpl.tags)
                self.responses = {}
                self.name = tpl.name
                self.path_regex = tpl.path_regex
                self.path_format = tpl.path_format
                self.param_convertors = tpl.param_convertors
                self.methods = set(tpl.methods)
                self.unique_id = tpl.unique_id
                self.status_code = tpl.status_code
                self.response_field = tpl.response_field
                self.stream_item_field = tpl.stream_item_field
                self.dependencies = []
                self.description = tpl.description
                self.response_fields = {}
                self.dependant = _clone_dependant(tpl.dependant, endpoint)
                self._flat_dependant = _clone_dependant(
                    tpl.flat_dependant, endpoint if tpl.flat_has_call else None
                )
                self._embed_body_fields = tpl.embed_body_fields
                self.body_field = tpl.body_field
                self.is_sse_stream = tpl.is_sse_stream
                self.is_json_stream = tpl.is_json_stream
                self.app = request_response(self.get_route_handler())
                return

        super().__init__(
            path,
            endpoint,
            response_model=response_model,
            status_code=status_code,
            tags=tags,
            dependencies=dependencies,
            summary=summary,
            description=description,
            response_description=response_description,
            responses=responses,
            deprecated=deprecated,
            name=name,
            methods=methods,
            operation_id=operation_id,
            response_model_include=response_model_include,
            response_model_exclude=response_model_exclude,
            response_model_by_alias=response_model_by_alias,
            response_model_exclude_unset=response_model_exclude_unset,
            response_model_exclude_defaults=response_model_exclude_defaults,
            response_model_exclude_none=response_model_exclude_none,
            include_in_schema=include_in_schema,
            response_class=response_class,
            dependency_overrides_provider=dependency_overrides_provider,
            callbacks=callbacks,
            openapi_extra=openapi_extra,
            generate_unique_id_function=generate_unique_id_function,
            strict_content_type=strict_content_type,
        )

        # Only cache when the route has no sub-dependencies (which could hold closures).
        if cache_key is not None and not self.dependant.dependencies and not self._flat_dependant.dependencies:
            tpl = _RouteTemplate(
                path=self.path,
                stream_item_type=self.stream_item_type,
                response_model=self.response_model,
                summary=self.summary,
                response_description=self.response_description,
                deprecated=self.deprecated,
                operation_id=self.operation_id,
                response_model_include=self.response_model_include,
                response_model_exclude=self.response_model_exclude,
                response_model_by_alias=self.response_model_by_alias,
                response_model_exclude_unset=self.response_model_exclude_unset,
                response_model_exclude_defaults=self.response_model_exclude_defaults,
                response_model_exclude_none=self.response_model_exclude_none,
                include_in_schema=self.include_in_schema,
                response_class=self.response_class,
                generate_unique_id_function=self.generate_unique_id_function,
                strict_content_type=self.strict_content_type,
                tags=tuple(self.tags),
                name=self.name,
                path_regex=self.path_regex,
                path_format=self.path_format,
                param_convertors=self.param_convertors,
                methods=frozenset(self.methods),
                unique_id=self.unique_id,
                status_code=self.status_code,
                response_field=self.response_field,
                stream_item_field=self.stream_item_field,
                description=self.description,
                dependant=_strip_dependant(self.dependant),
                flat_dependant=_strip_dependant(self._flat_dependant),
                flat_has_call=self._flat_dependant.call is endpoint,
                embed_body_fields=self._embed_body_fields,
                body_field=self.body_field,
                is_sse_stream=self.is_sse_stream,
                is_json_stream=self.is_json_stream,
            )
            with _CACHE_LOCK:
                _TEMPLATES[cache_key] = tpl
