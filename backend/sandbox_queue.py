"""Short-lived, source-free tickets for a single API event loop."""

import time
from secrets import token_hex


class TicketQueue:
    def __init__(self):
        self.active = None
        self.waiting = {}

    def prune(self):
        now = time.monotonic()
        for owner, (_, seen, created) in list(self.waiting.items()):
            if now - seen >= 15 or now - created >= 600:
                del self.waiting[owner]

    def join(self, owner):
        self.prune()
        if owner in self.waiting or len(self.waiting) >= 24:
            return None
        now = time.monotonic()
        ticket = token_hex(16)
        self.waiting[owner] = (ticket, now, now)
        return ticket

    def status(self, owner, ticket, cancel=False):
        self.prune()
        row = self.waiting.get(owner)
        if not row or row[0] != ticket:
            return None
        if cancel:
            del self.waiting[owner]
            return {"state": "cancelled"}
        position = list(self.waiting).index(owner) + 1
        ready = self.active is None and position == 1
        # A ready client cannot keep the head occupied by polling forever.
        if not ready:
            self.waiting[owner] = (ticket, time.monotonic(), row[2])
        return {"ticket": ticket, "position": position, "state": "ready" if ready else "waiting"}

    def claim(self, owner, ticket):
        self.prune()
        if self.active is not None:
            return False
        if ticket:
            status = self.status(owner, ticket)
            if not status or status["state"] != "ready":
                return False
            del self.waiting[owner]
        elif self.waiting:
            return False
        self.active = owner
        return True

    def release(self):
        # Let every other waiting account take a turn before this one repeats.
        owner = self.active
        if owner in self.waiting:
            self.waiting[owner] = self.waiting.pop(owner)
        self.active = None


class RequestCapacity:
    """Keep expensive routes bounded independently of short sandbox polls."""

    def __init__(self, app):
        self.app = app
        self.running = 0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in {
            "/api/v1/analyses/code-tests",
            "/api/v1/analyses/sandbox-queue",
            "/health",
        }:
            return await self.app(scope, receive, send)
        if self.running >= 3:
            from starlette.responses import JSONResponse

            return await JSONResponse(
                {"error": {"code": "busy", "message": "Server busy. Retry shortly."}},
                status_code=503,
                headers={"Retry-After": "2"},
            )(scope, receive, send)
        self.running += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.running -= 1
