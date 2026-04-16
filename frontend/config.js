/**
 * Frontend configuration
 *
 * When deploying the frontend on a separate machine from the backend,
 * set either __APP_CONFIG__.backendHttpBase or BACKEND_URL to the backend address.
 * Examples:
 *   window.__APP_CONFIG__ = { backendHttpBase: "http://192.168.1.100:8000" };
 *   window.BACKEND_URL = "https://api.example.com";
 *
 * Leave it empty (or as the empty string "") to use the same host
 * as the frontend (default, for same-machine / reverse-proxy deployments).
 */
window.__APP_CONFIG__ = {
    backendHttpBase: "http://127.0.0.1:8000",
};

window.BACKEND_URL = window.BACKEND_URL || "";
