"""Pinned JSON-RPC transport and exact request/response evidence."""

from __future__ import annotations

import base64
from dataclasses import dataclass, replace
import hashlib
import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Mapping, Optional

from .version import SCANNER_VERSION


Transport = Callable[[bytes], bytes]
MASK_64 = (1 << 64) - 1
KECCAK_ROUND_CONSTANTS = (
    0x0000000000000001,
    0x0000000000008082,
    0x800000000000808A,
    0x8000000080008000,
    0x000000000000808B,
    0x0000000080000001,
    0x8000000080008081,
    0x8000000000008009,
    0x000000000000008A,
    0x0000000000000088,
    0x0000000080008009,
    0x000000008000000A,
    0x000000008000808B,
    0x800000000000008B,
    0x8000000000008089,
    0x8000000000008003,
    0x8000000000008002,
    0x8000000000000080,
    0x000000000000800A,
    0x800000008000000A,
    0x8000000080008081,
    0x8000000000008080,
    0x0000000080000001,
    0x8000000080008008,
)
KECCAK_ROTATIONS = (
    (0, 36, 3, 41, 18),
    (1, 44, 10, 45, 2),
    (62, 6, 43, 15, 61),
    (28, 55, 25, 21, 56),
    (27, 20, 39, 8, 14),
)


class RpcProtocolError(RuntimeError):
    pass


def _rotl64(value: int, count: int) -> int:
    if count == 0:
        return value & MASK_64
    return ((value << count) | (value >> (64 - count))) & MASK_64


def _keccak_f1600(state: List[int]) -> None:
    for constant in KECCAK_ROUND_CONSTANTS:
        columns = [
            state[x] ^ state[x + 5] ^ state[x + 10] ^ state[x + 15] ^ state[x + 20]
            for x in range(5)
        ]
        differences = [columns[(x - 1) % 5] ^ _rotl64(columns[(x + 1) % 5], 1) for x in range(5)]
        for y in range(5):
            for x in range(5):
                state[x + 5 * y] ^= differences[x]

        rotated = [0] * 25
        for y in range(5):
            for x in range(5):
                new_x = y
                new_y = (2 * x + 3 * y) % 5
                rotated[new_x + 5 * new_y] = _rotl64(
                    state[x + 5 * y], KECCAK_ROTATIONS[x][y]
                )

        for y in range(5):
            row = rotated[5 * y : 5 * y + 5]
            for x in range(5):
                state[x + 5 * y] = row[x] ^ ((~row[(x + 1) % 5]) & row[(x + 2) % 5])
                state[x + 5 * y] &= MASK_64
        state[0] ^= constant


def keccak256(data: bytes) -> bytes:
    """Ethereum Keccak-256 (legacy 0x01 domain padding), stdlib-only."""

    if not isinstance(data, bytes):
        raise TypeError("keccak input must be bytes")
    rate = 136
    padded = bytearray(data)
    padded.append(0x01)
    padded.extend(b"\x00" * ((rate - len(padded) % rate) % rate))
    padded[-1] ^= 0x80
    state = [0] * 25
    for offset in range(0, len(padded), rate):
        block = padded[offset : offset + rate]
        for lane in range(rate // 8):
            state[lane] ^= int.from_bytes(block[lane * 8 : lane * 8 + 8], "little")
        _keccak_f1600(state)
    output = b"".join(value.to_bytes(8, "little") for value in state[: rate // 8])
    return output[:32]


def keccak256_hex(runtime_hex: str) -> str:
    if not isinstance(runtime_hex, str) or not runtime_hex.startswith("0x"):
        raise RpcProtocolError("runtime bytecode must be 0x-prefixed hex")
    body = runtime_hex[2:]
    if len(body) % 2:
        raise RpcProtocolError("runtime bytecode has odd-length hex")
    try:
        raw = bytes.fromhex(body)
    except ValueError as exc:
        raise RpcProtocolError("runtime bytecode is malformed hex") from exc
    return "0x" + keccak256(raw).hex()


@dataclass(frozen=True)
class RpcEvidence:
    method: str
    params: List[Any]
    request: Mapping[str, Any]
    request_raw: bytes
    request_raw_sha256: str
    response: Mapping[str, Any]
    result: Any
    raw: bytes
    raw_sha256: str
    block_number: Optional[int]

    def archive_bytes(self) -> bytes:
        payload = {
            "method": self.method,
            "params": self.params,
            "request": self.request,
            "requestRawBase64": base64.b64encode(self.request_raw).decode("ascii"),
            "requestSha256": self.request_raw_sha256,
            "response": self.response,
            "responseRawBase64": base64.b64encode(self.raw).decode("ascii"),
            "responseSha256": self.raw_sha256,
        }
        return (json.dumps(payload, sort_keys=True, indent=2, separators=(",", ": ")) + "\n").encode()


class HttpJsonTransport:
    USER_AGENT = "mETF-admission-scanner/{} (+https://github.com/meme-etf)".format(
        SCANNER_VERSION
    )

    RETRYABLE_STATUS = {429, 500, 502, 503, 504}

    def __init__(
        self,
        url: str,
        timeout: float = 30.0,
        *,
        max_attempts: int = 4,
        initial_backoff_seconds: float = 0.25,
        maximum_backoff_seconds: float = 2.0,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        if initial_backoff_seconds < 0 or maximum_backoff_seconds < 0:
            raise ValueError("retry backoff must be non-negative")
        self.url = url
        self.timeout = timeout
        self.max_attempts = max_attempts
        self.initial_backoff_seconds = initial_backoff_seconds
        self.maximum_backoff_seconds = maximum_backoff_seconds
        self.sleeper = sleeper

    def _delay(self, attempt: int, retry_after: Optional[str]) -> float:
        delay = min(
            self.maximum_backoff_seconds,
            self.initial_backoff_seconds * (2 ** max(0, attempt - 1)),
        )
        if retry_after is not None:
            try:
                parsed = float(retry_after)
            except (TypeError, ValueError):
                parsed = 0.0
            if parsed >= 0:
                delay = min(self.maximum_backoff_seconds, max(delay, parsed))
        return delay

    def __call__(self, payload: bytes) -> bytes:
        request = urllib.request.Request(
            self.url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": self.USER_AGENT,
            },
        )
        for attempt in range(1, self.max_attempts + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    return response.read()
            except urllib.error.HTTPError as exc:
                if exc.code not in self.RETRYABLE_STATUS or attempt == self.max_attempts:
                    raise
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
            except (urllib.error.URLError, TimeoutError, socket.timeout):
                if attempt == self.max_attempts:
                    raise
                retry_after = None
            self.sleeper(self._delay(attempt, retry_after))
        raise RuntimeError("unreachable HTTP retry state")


class PinnedRpcClient:
    def __init__(self, chain_id: int, block_number: int, transport: Transport) -> None:
        if chain_id <= 0 or block_number <= 0:
            raise ValueError("chain_id and block_number must be positive")
        self.chain_id = chain_id
        self.block_number = block_number
        self.block_tag = hex(block_number)
        self.transport = transport
        self._next_id = 1
        self.chain_id_evidence: Optional[RpcEvidence] = None

    def _request(self, method: str, params: List[Any], pinned: bool) -> RpcEvidence:
        request_id = self._next_id
        self._next_id += 1
        request_object = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        }
        payload = json.dumps(request_object, sort_keys=True, separators=(",", ":")).encode()
        try:
            raw = self.transport(payload)
        except Exception as exc:
            if isinstance(exc, AssertionError):
                raise
            raise RpcProtocolError("JSON-RPC transport failed") from exc
        if not isinstance(raw, bytes):
            raise RpcProtocolError("transport must return raw bytes")
        try:
            response = json.loads(raw)
        except (UnicodeDecodeError, ValueError) as exc:
            raise RpcProtocolError("invalid JSON-RPC response") from exc
        if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
            raise RpcProtocolError("invalid JSON-RPC envelope")
        if response.get("id") != request_id:
            raise RpcProtocolError("JSON-RPC response id mismatch")
        if "error" in response or "result" not in response:
            raise RpcProtocolError("JSON-RPC call failed: {}".format(response.get("error")))
        return RpcEvidence(
            method=method,
            params=params,
            request=request_object,
            request_raw=payload,
            request_raw_sha256=hashlib.sha256(payload).hexdigest(),
            response=response,
            result=response["result"],
            raw=raw,
            raw_sha256=hashlib.sha256(raw).hexdigest(),
            block_number=self.block_number if pinned else None,
        )

    def assert_chain_id(self) -> int:
        evidence = self._request("eth_chainId", [], pinned=False)
        self.chain_id_evidence = evidence
        try:
            actual = int(evidence.result, 16)
        except (TypeError, ValueError) as exc:
            raise RpcProtocolError("invalid eth_chainId result") from exc
        if actual != self.chain_id:
            raise RpcProtocolError("wrong chain: expected {}, got {}".format(self.chain_id, actual))
        return actual

    def get_block(self, number: int) -> RpcEvidence:
        if number <= 0:
            raise ValueError("block number must be positive")
        tag = hex(number)
        evidence = self._request("eth_getBlockByNumber", [tag, False], pinned=True)
        if not isinstance(evidence.result, dict) or evidence.result.get("number") != tag:
            raise RpcProtocolError("block number mismatch")
        return replace(evidence, block_number=number)

    def get_snapshot_block(self) -> RpcEvidence:
        return self.get_block(self.block_number)

    def get_confirmation_block(self) -> RpcEvidence:
        return self.get_block(self.block_number + 1)

    def get_code(self, address: str) -> RpcEvidence:
        return self._request("eth_getCode", [address, self.block_tag], pinned=True)

    def get_code_at(self, address: str, block_number: int) -> RpcEvidence:
        if block_number < 0 or block_number > self.block_number:
            raise ValueError("historical code block must be within the pinned snapshot")
        evidence = self._request(
            "eth_getCode", [address, hex(block_number)], pinned=False
        )
        return replace(evidence, block_number=block_number)

    def get_block_receipts(self, block_number: int) -> RpcEvidence:
        if block_number <= 0 or block_number > self.block_number:
            raise ValueError("receipt block must be within the pinned snapshot")
        evidence = self._request(
            "eth_getBlockReceipts", [hex(block_number)], pinned=False
        )
        return replace(evidence, block_number=block_number)

    def eth_call(self, call: Mapping[str, Any]) -> RpcEvidence:
        return self._request("eth_call", [dict(call), self.block_tag], pinned=True)

    def eth_call_at(
        self, call: Mapping[str, Any], block_number: int
    ) -> RpcEvidence:
        if block_number < 0 or block_number > self.block_number:
            raise ValueError("historical call block must be within the pinned snapshot")
        evidence = self._request(
            "eth_call", [dict(call), hex(block_number)], pinned=False
        )
        return replace(evidence, block_number=block_number)

    def get_logs(
        self,
        *,
        address: str,
        from_block: int,
        to_block: int,
        topics: List[Any],
    ) -> RpcEvidence:
        if (
            from_block < 0
            or to_block < from_block
            or to_block > self.block_number
        ):
            raise ValueError("log range must be ordered within the pinned snapshot")
        value = {
            "address": address,
            "fromBlock": hex(from_block),
            "toBlock": hex(to_block),
            "topics": list(topics),
        }
        evidence = self._request("eth_getLogs", [value], pinned=False)
        return replace(evidence, block_number=self.block_number)

    def get_storage_at(self, address: str, slot: str) -> RpcEvidence:
        return self._request("eth_getStorageAt", [address, slot, self.block_tag], pinned=True)

    def get_proof(
        self, address: str, storage_slots: Optional[List[str]] = None
    ) -> RpcEvidence:
        slots = [] if storage_slots is None else list(storage_slots)
        return self._request(
            "eth_getProof", [address, slots, self.block_tag], pinned=True
        )

    def get_transaction_receipt(self, transaction_hash: str) -> RpcEvidence:
        evidence = self._request(
            "eth_getTransactionReceipt", [transaction_hash], pinned=False
        )
        result = evidence.result
        if not isinstance(result, Mapping):
            raise RpcProtocolError("transaction receipt result is malformed")
        try:
            block_number = int(result.get("blockNumber"), 16)
        except (TypeError, ValueError) as exc:
            raise RpcProtocolError(
                "transaction receipt block number is malformed"
            ) from exc
        if block_number < 0 or block_number > self.block_number:
            raise RpcProtocolError(
                "transaction receipt is outside the pinned snapshot"
            )
        return replace(evidence, block_number=block_number)
