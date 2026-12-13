// Swagger UI for /api/docs. Kept in a file rather than inline so the panel's
// Content-Security-Policy (script-src 'self') needs no exception.
(function () {
  "use strict";
  var element = document.getElementById("swagger-ui");
  if (!element || typeof window.SwaggerUIBundle !== "function") {
    return;
  }
  window.ui = window.SwaggerUIBundle({
    url: element.dataset.specUrl,
    domNode: element,
    deepLinking: true,
    // The token is entered with Authorize; keeping it across reloads would
    // leave it in localStorage, so it is not persisted.
    persistAuthorization: false,
    tryItOutEnabled: false,
    displayRequestDuration: true,
    filter: true,
    validatorUrl: null,
  });
})();
