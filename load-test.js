// k6 load test: pushes the request rate past the HighRequestRate threshold.
// Usage: docker compose up --build -d, then k6 run load-test.js
import http from "k6/http";
import { check, sleep } from "k6";

export const options = {
  stages: [
    { duration: "15s", target: 30 }, // ramp-up
    { duration: "50s", target: 30 }, // hold: the alert fires and the webhook logs
    { duration: "10s", target: 0 }, // ramp-down
  ],
  thresholds: {
    http_req_failed: ["rate<0.1"],
    http_req_duration: ["p(95)<500"],
  },
};

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";

export default function () {
  const res = http.get(`${BASE_URL}/messages`);
  check(res, { "status is 200": (r) => r.status === 200 });
  sleep(0.3);
}
