"""Keep authentication and credential-bearing HTTP responses out of caches."""
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class PrivateResponseCacheControl:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        path = scope.get('path', '')
        private = (path == '/api/v1/auth' or path.startswith('/api/v1/auth/')
                   or any(name.lower() == b'authorization' for name, _ in scope.get('headers', [])))
        if not private:
            return await self.app(scope, receive, send)

        async def send_private(message: Message):
            if message['type'] == 'http.response.start':
                MutableHeaders(scope=message)['Cache-Control'] = 'no-store'
            await send(message)

        await self.app(scope, receive, send_private)
