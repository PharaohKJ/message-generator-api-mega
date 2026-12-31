"""署名付きカーソルの符号化と検証。
形式は ``<payload の base64url>.<HMAC-SHA256 署名の base64url>``。payload は、位置（SK）、
API_Client、Owner_ID、検索条件のハッシュを持つ。署名の鍵は、旧版の検索（job_repository）と
同じ SSM の署名用シークレット。これにより、改ざんしたカーソル、別の呼び出し元のカーソル、
別の検索条件のカーソルは、すべて ``InvalidCursorError`` になる。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Sequence

from message_api.app.ports import InvalidCursorError


def conditions_hash(*parts: str | Sequence[str] | None) -> str:
    """操作名と検索条件のハッシュ（カーソルを同じ検索に結び付けるため）。"""
    canonical = json.dumps(list(parts), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _sign(secret: bytes, data: bytes) -> bytes:
    if not secret:
        raise RuntimeError("カーソルの署名鍵（cursor_secret）が設定されていません")
    return hmac.new(secret, data, hashlib.sha256).digest()


def encode_cursor(secret: bytes, sk: str, client_id: str, owner_id: str, cond_hash: str) -> str:
    """位置（SK）と呼び出し元、検索条件を、署名つきのカーソルにする。"""
    payload = json.dumps(
        {"sk": sk, "c": client_id, "o": owner_id, "h": cond_hash},
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    body = base64.urlsafe_b64encode(payload).rstrip(b"=")
    signature = base64.urlsafe_b64encode(_sign(secret, body)).rstrip(b"=")
    return f"{body.decode()}.{signature.decode()}"


def decode_cursor(
    secret: bytes, cursor: str, client_id: str, owner_id: str, cond_hash: str, sk_prefix: str
) -> str:
    """カーソルを検証して位置（SK）を返す。不正なら InvalidCursorError。
    SK は、検索が読む範囲の接頭辞 ``sk_prefix`` で始まらなければならない。
    """
    try:
        body_text, signature_text = cursor.split(".")
        body = body_text.encode("ascii")
        signature = base64.urlsafe_b64decode(signature_text + "=" * (-len(signature_text) % 4))
        if not hmac.compare_digest(signature, _sign(secret, body)):
            raise InvalidCursorError("カーソルの署名が正しくありません")
        payload = json.loads(base64.urlsafe_b64decode(body_text + "=" * (-len(body_text) % 4)))
        sk = payload["sk"]
        if (
            not isinstance(sk, str)
            or not sk.startswith(sk_prefix)
            or payload["c"] != client_id
            or payload["o"] != owner_id
            or payload["h"] != cond_hash
        ):
            raise InvalidCursorError("カーソルがこの検索のものではありません")
    except InvalidCursorError:
        raise
    except (ValueError, KeyError, TypeError, binascii.Error, UnicodeError) as error:
        raise InvalidCursorError("カーソルの形式が正しくありません") from error
    return sk
