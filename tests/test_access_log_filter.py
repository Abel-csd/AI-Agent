import logging
import unittest

from run import FrameRequestAccessFilter, create_log_config


def access_record(path):
    return logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:50000", "GET", path, "1.1", 200),
        exc_info=None,
    )


class AccessLogFilterTests(unittest.TestCase):
    def test_hides_worker_polling_requests(self):
        request_filter = FrameRequestAccessFilter()

        self.assertFalse(request_filter.filter(
            access_record("/api/workers/vm-worker-b/frame?t=1790144177026")
        ))
        self.assertFalse(request_filter.filter(access_record("/api/workers?_=1790144794958")))
        self.assertTrue(request_filter.filter(access_record("/api/workers/vm-worker-b/frame-data")))
        self.assertTrue(request_filter.filter(access_record("/api/health")))

    def test_uvicorn_access_handler_uses_filter(self):
        config = create_log_config()
        self.assertIn("hide_frame_requests", config["handlers"]["access"]["filters"])


if __name__ == "__main__":
    unittest.main()