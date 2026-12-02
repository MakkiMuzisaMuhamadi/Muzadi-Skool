"""
Public demo school (e.g. demo.muzaditechnologies.com).

Visitors are signed in automatically as one shared, READ-ONLY account
(settings.DEMO_VISITOR_USERNAME). The school's real admin (you) signs in
normally and can add / change data as usual.

How it works
------------
* Switched on by DEMO_SCHOOL_SUBDOMAIN in .env (e.g. "demo"). Empty = off.
* Anonymous visitor opens any page of the demo school -> signed in as the
  demo visitor and sent to the same page (the login page -> dashboard).
* The demo visitor can open, search, print and download everything, but:
    1. every POST / PUT / PATCH / DELETE is refused with a friendly page
       (or a JSON 403 for AJAX), except signing out and the session ping;
    2. every page they open runs inside a database transaction that is
       ALWAYS rolled back, so even a page that saves something on GET
       cannot change the demo data;
    3. pages for changing the account itself (password, email, username)
       are closed.
* Staff sign in (you): open  demo.<domain>/login/?staff=1
  That shows the normal sign-in form and remembers this browser for 30 days
  (so signing out brings you back to the form, not into the demo).
  /?demo=1 forgets it and goes back to the visitor view.

Create the visitor account once:
    python manage.py setup_demo_visitor
"""
from __future__ import annotations

from django.conf import settings
from django.contrib.auth import login, logout
from django.db import transaction
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import Resolver404, resolve

STAFF_COOKIE = "demo_staff"
STAFF_COOKIE_DAYS = 30

# POSTs the visitor may still make.
VISITOR_ALLOWED_POST_URL_NAMES = {"logout", "session_keepalive", "session_idle_logout"}

# Pages the visitor may not even open.
VISITOR_BLOCKED_URL_NAMES = {
    "change_password", "change_email", "change_username", "set_new_password",
    "verify_email", "password_reset_start", "password_reset_choose",
    "password_reset_verify",
}

# Requests that must never trigger an automatic sign-in.
NO_AUTO_LOGIN_URL_NAMES = {
    "pwa_manifest", "pwa_service_worker", "pwa_offline", "favicon", "protected_media",
    "session_keepalive", "session_idle_logout", "logout",
    "password_reset_start", "password_reset_choose", "password_reset_verify", "password_reset_cancel",
    "verify_email", "cancel_verification",
}

BOT_WORDS = ("bot", "spider", "crawl", "slurp", "preview", "facebookexternalhit", "whatsapp")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def demo_subdomain() -> str:
    return (getattr(settings, "DEMO_SCHOOL_SUBDOMAIN", "") or "").strip().lower()


def visitor_username() -> str:
    return getattr(settings, "DEMO_VISITOR_USERNAME", "demo_visitor") or "demo_visitor"


def is_demo_school(school) -> bool:
    sub = demo_subdomain()
    return bool(sub and school is not None and (school.subdomain or "").lower() == sub)


def is_demo_visitor(user) -> bool:
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if user.username != visitor_username():
        return False
    profile = getattr(user, "profile", None)
    return is_demo_school(getattr(profile, "school", None))


def get_visitor_user(school):
    from django.contrib.auth.models import User
    return (User.objects.select_related("profile")
            .filter(username=visitor_username(), is_active=True, profile__school=school)
            .first())


def _url_name(request):
    try:
        return resolve(request.path_info).url_name
    except Resolver404:
        return None


def _wants_json(request):
    return (request.headers.get("x-requested-with") == "XMLHttpRequest"
            or "application/json" in (request.headers.get("accept") or ""))


def _is_static(path):
    for prefix in (settings.STATIC_URL, settings.MEDIA_URL):
        if prefix:
            p = prefix if prefix.startswith("/") else "/" + prefix
            if path.startswith(p):
                return True
    return False


def _is_bot(request):
    ua = (request.META.get("HTTP_USER_AGENT") or "").lower()
    return not ua or any(word in ua for word in BOT_WORDS)


def _read_only_response(request):
    if _wants_json(request):
        return JsonResponse({"ok": False, "error": "demo_read_only",
                             "message": "This is a demo. Changes are not saved."}, status=403)
    return render(request, "tenancy/demo_read_only.html",
                  {"school": getattr(request, "school", None)}, status=403)


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------
class DemoModeMiddleware:
    """Register right after mainApp.middleware.TenantMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tenant = getattr(request, "tenant", None)
        school = getattr(request, "school", None)
        if not (tenant is not None and tenant.is_school and is_demo_school(school)):
            return self.get_response(request)
        if _is_static(request.path_info):
            return self.get_response(request)

        request.is_demo_school = True
        url_name = _url_name(request)
        user = request.user

        # ?staff=1 -> show the normal sign-in form (for you), remember this browser.
        if url_name == "login" and request.GET.get("staff") == "1":
            if is_demo_visitor(user):
                logout(request)
            response = self.get_response(request)
            response.set_cookie(STAFF_COOKIE, "1", max_age=STAFF_COOKIE_DAYS * 86400,
                                httponly=True, samesite="Lax",
                                secure=getattr(settings, "SESSION_COOKIE_SECURE", False))
            return response

        # ?demo=1 -> forget "staff" and go back to the visitor view.
        if request.GET.get("demo") == "1" and not (user.is_authenticated and not is_demo_visitor(user)):
            if user.is_authenticated:
                logout(request)
            response = self._auto_login(request, url_name, force=True)
            if response is not None:
                response.delete_cookie(STAFF_COOKIE)
                return response

        if not user.is_authenticated:
            response = self._auto_login(request, url_name)
            return response or self.get_response(request)

        if not is_demo_visitor(user):
            return self.get_response(request)      # you / real staff: normal system

        # ---- the read-only demo visitor ----
        if url_name in VISITOR_BLOCKED_URL_NAMES:
            return _read_only_response(request)
        if request.method not in ("GET", "HEAD", "OPTIONS") and url_name not in VISITOR_ALLOWED_POST_URL_NAMES:
            return _read_only_response(request)
        if url_name in VISITOR_ALLOWED_POST_URL_NAMES:
            return self.get_response(request)

        # Safety net: whatever this page writes to the database is undone.
        with transaction.atomic():
            response = self.get_response(request)
            transaction.set_rollback(True)
        return response

    def _auto_login(self, request, url_name, force=False):
        if request.method not in ("GET", "HEAD"):
            return None
        if url_name in NO_AUTO_LOGIN_URL_NAMES or _wants_json(request) or _is_bot(request):
            return None
        if not force and request.COOKIES.get(STAFF_COOKIE) == "1":
            return None            # you chose "staff sign in" in this browser
        visitor = get_visitor_user(request.school)
        if visitor is None:
            return None            # not set up yet: normal login page
        login(request, visitor, backend="django.contrib.auth.backends.ModelBackend")
        if url_name == "login" or url_name is None:
            from django.utils.http import url_has_allowed_host_and_scheme

            from mainApp.accounts import landing_url_for
            nxt = request.GET.get("next") or ""
            if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()},
                                                       require_https=request.is_secure()):
                return HttpResponseRedirect(nxt)
            return HttpResponseRedirect(landing_url_for(visitor))
        params = request.GET.copy()
        params.pop("demo", None)
        query = params.urlencode()
        return HttpResponseRedirect(request.path + (f"?{query}" if query else ""))


# ---------------------------------------------------------------------------
# Template values (banner in dashboard/base.html)
# ---------------------------------------------------------------------------
def demo_context(request):
    user = getattr(request, "user", None)
    if not getattr(request, "is_demo_school", False):
        return {}
    return {
        "is_demo_school": True,
        "is_demo_visitor": is_demo_visitor(user),
    }
