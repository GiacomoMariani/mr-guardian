"""FastAPI building blocks shared by every route: settings, secrets, and JSON bodies."""

import json
from collections.abc import Collection
from hmac import compare_digest
from typing import Annotated, Any, get_origin, override

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request, Security
from fastapi.routing import APIRoute
from fastapi.security import APIKeyHeader
from pydantic import TypeAdapter, ValidationError

from mr_guardian.config import Settings, get_settings
from mr_guardian.storage import LARGEST_INTEGER

SettingsDep = Annotated[Settings, Depends(get_settings)]
RowId = Annotated[int, Path(ge=-LARGEST_INTEGER, le=LARGEST_INTEGER)]


async def _review_id(review_id: RowId) -> int:
    """Refuse the numbers SQLite never assigns with the documented 400."""
    if review_id < 1:
        raise HTTPException(400, "Review ID must be a positive integer.")
    return review_id


ReviewId = Annotated[int, Depends(_review_id)]
Limit = Annotated[int, Query(ge=1, le=500, description="Number of rows, most recent first.")]

_admin_token_header = APIKeyHeader(name="X-MR-Guardian-Admin-Token", auto_error=False)


def secrets_match(supplied: str | None, expected: str) -> bool:
    """Compare a header value with a secret in constant time, whatever it contains.

    Starlette decodes headers as latin-1. curl and GitLab send UTF-8, so encoding back as
    latin-1 restores their bytes; Python's urllib and requests send latin-1, so their text is
    already right. ``compare_digest`` accepts non-ASCII text only as bytes. A blank secret
    matches nothing.
    """
    text = supplied or ""
    wanted = expected.encode("utf-8", "surrogateescape")
    same = compare_digest(text.encode("latin-1"), wanted) | compare_digest(
        text.encode("utf-8"), wanted
    )
    return same and bool(expected.strip())


async def require_admin(
    settings: SettingsDep,
    token: Annotated[str | None, Security(_admin_token_header)],
) -> None:
    """Refuse the request unless it carries the configured admin token."""
    if not settings.admin_token:
        raise HTTPException(
            status_code=503,
            detail=(
                "MR Guardian admin token is not configured. Set MR_GUARDIAN_ADMIN_TOKEN "
                "on the server to enable this endpoint."
            ),
        )
    if not secrets_match(token, settings.admin_token):
        raise HTTPException(status_code=401, detail="Invalid MR Guardian admin token.")


async def verify_gitlab_token(
    settings: SettingsDep,
    x_gitlab_token: Annotated[str | None, Header()] = None,
) -> None:
    """Check the GitLab webhook secret when one is configured."""
    secret = settings.gitlab_webhook_secret
    if secret and not secrets_match(x_gitlab_token, secret):
        raise HTTPException(status_code=401, detail="Invalid GitLab webhook token.")


class JsonBody:
    """Dependency that reads one validated JSON body.

    Declared as a dependency rather than a native body parameter for two reasons: FastAPI
    parses native bodies *before* it runs dependencies, so the admin check would come too
    late; and native errors are 422 lists, not the documented 400 messages.

    ``server_fields`` are what storage adds to this record. They are ignored, so a client may
    send a record back exactly as it was read. Any other unknown field is refused.
    """

    def __init__(self, schema: Any, *, invalid: str, server_fields: Collection[str] = ()) -> None:
        self._adapter: TypeAdapter[Any] = TypeAdapter(schema)
        self._invalid = invalid
        self._server_fields = frozenset(server_fields)
        self._container: type = list if get_origin(schema) is list else dict
        self._kind = "array" if self._container is list else "object"

    async def __call__(self, request: Request) -> Any:
        """Parse and validate the request body, or raise the documented 400."""
        try:
            raw = await request.json()
            json.dumps(raw, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError as exc:  # JSON can hold half of an emoji, SQLite cannot
            detail = "Invalid JSON payload: a text contains half of an emoji."
            raise HTTPException(status_code=400, detail=detail) from exc
        except (ValueError, RecursionError) as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON payload.") from exc
        if not isinstance(raw, self._container):
            raise HTTPException(status_code=400, detail=f"Expected JSON {self._kind} payload.")
        try:
            return self._validate(raw)
        except ValidationError as exc:
            raise HTTPException(status_code=400, detail=f"{self._invalid}: {exc}") from exc

    def _validate(self, raw: Any) -> Any:
        """Refuse a field that no model has: a misspelt one must not vanish."""
        try:
            return self._adapter.validate_python(raw, extra="forbid")
        except ValidationError as exc:
            unknown = {
                ".".join(part for part in error["loc"] if isinstance(part, str))
                for error in exc.errors()
                if error["type"] == "extra_forbidden"
            }
            if not unknown <= self._server_fields:
                raise
        return self._adapter.validate_python(raw, extra="ignore")  # names only real mistakes

    def openapi(self) -> dict[str, Any]:
        """Describe this body as an OpenAPI ``requestBody``."""
        schema = self._adapter.json_schema(ref_template="#/components/schemas/{model}")
        for model in (schema, *schema.get("$defs", {}).values()):
            if "properties" in model:
                model["additionalProperties"] = False  # as _validate does
        return {"required": True, "content": {"application/json": {"schema": schema}}}


def json_body(schema: Any, *, invalid: str, server_fields: Collection[str] = ()) -> Any:
    """Declare a validated JSON body: ``Annotated[Model, json_body(Model, invalid=...)]``."""
    return Depends(JsonBody(schema, invalid=invalid, server_fields=server_fields))


class DocumentedFastAPI(FastAPI):
    """FastAPI app whose OpenAPI document also describes the bodies read by ``JsonBody``."""

    @override
    def openapi(self) -> dict[str, Any]:
        """Return the OpenAPI document, adding request bodies and their models once."""
        if self.openapi_schema is not None:
            return self.openapi_schema
        spec = super().openapi()
        for route in self.routes:
            if not isinstance(route, APIRoute) or not route.include_in_schema:
                continue
            for dependency in route.dependant.dependencies:
                if isinstance(dependency.call, JsonBody):
                    body = dependency.call.openapi()
                    schema = body["content"]["application/json"]["schema"]
                    spec["components"]["schemas"].update(schema.pop("$defs", {}))
                    for method in route.methods:
                        spec["paths"][route.path_format][method.lower()]["requestBody"] = body
        return spec
