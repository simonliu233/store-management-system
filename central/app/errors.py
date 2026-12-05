class DomainError(Exception):
    def __init__(self, code, status=422, *, retry=False):
        super().__init__(code)
        self.code = code
        self.status = status
        self.retry = retry
