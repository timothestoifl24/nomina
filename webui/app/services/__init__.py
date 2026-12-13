"""The panel's business logic, independent of HTML.

The views in :mod:`app.views` and any other interface (a JSON API) call these
functions the same way:

* Plain Python arguments in; no ``request``, ``flash`` or ``redirect``.
* The acting :class:`~app.models.User` comes first, and every function checks
  its role and zone grants itself.
* Backend clients (PowerDNS, the recursor) are passed in, so the caller picks
  the server -- and tests the transport.
* Writes return an :class:`~app.services._common.Outcome` whose ``notices``
  are the ``(message, category)`` pairs to tell the operator, in order; reads
  return data or model objects.
* Failures raise the typed exceptions in :mod:`app.services.errors`.
* Every write is audited, and takes ``via`` (``"ui"`` by default; an API
  passes ``"api"``), which the audit trail records.

Modules: :mod:`.zones`, :mod:`.records`, :mod:`.dnssec`, :mod:`.forwarding`,
:mod:`.traffic`, :mod:`.users`.
"""
