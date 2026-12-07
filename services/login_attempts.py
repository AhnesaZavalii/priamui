from collections import OrderedDict
from threading import Lock
from time import monotonic


MAX_ATTEMPTS = 5
WINDOW_SECONDS = 300
MAX_ADDRESSES = 10_000

_attempts = OrderedDict()
_lock = Lock()


def reserve_attempt(address):
    # Резервуємо спробу до перевірки пароля, щоб паралельні запити теж рахувалися.
    with _lock:
        now = monotonic()
        while _attempts:
            oldest_address = next(iter(_attempts))
            expires_at, _ = _attempts[oldest_address]
            if expires_at > now:
                break
            _attempts.popitem(last=False)

        if address in _attempts:
            expires_at, count = _attempts[address]
        elif len(_attempts) < MAX_ADDRESSES:
            expires_at, count = now + WINDOW_SECONDS, 0
        else:
            return None

        if count >= MAX_ATTEMPTS:
            return None

        _attempts[address] = expires_at, count + 1
        return expires_at


def release_attempt(address, reservation):
    with _lock:
        expires_at, count = _attempts.get(address, (None, 0))
        if expires_at == reservation:
            if count == 1:
                del _attempts[address]
            else:
                _attempts[address] = expires_at, count - 1
