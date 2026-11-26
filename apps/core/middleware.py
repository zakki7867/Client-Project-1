from .views import HealthCheckView


class HealthzBypassMiddleware:
    """Serve /healthz/ directly before SecurityMiddleware and CommonMiddleware so probes bypass SSL redirect and Host checks."""

    def __init__(self, get_response):
        self.get_response = get_response
        self._health_view = HealthCheckView.as_view()

    def __call__(self, request):
        if request.path_info in ("/healthz", "/healthz/"):
            return self._health_view(request)
        return self.get_response(request)
