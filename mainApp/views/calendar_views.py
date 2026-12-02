from django.shortcuts import get_object_or_404, render, redirect
from django.views import View
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib import messages
from django.http import JsonResponse, HttpResponse, HttpResponseRedirect
from django.urls import reverse_lazy
from django.views.generic import ListView, CreateView, DeleteView
from django.utils import timezone
from django.template.loader import render_to_string
from django.db.models import Q
from datetime import datetime, timedelta
import calendar
from django.views.generic import ListView, CreateView, UpdateView, DeleteView
from django.urls import reverse_lazy
from weasyprint import HTML, CSS

from mainApp.models.models import *
from mainApp.models.calendar import *
from django.contrib.auth.mixins import UserPassesTestMixin
from mainApp import tenancy


# ---------------------------------------------------------------------------
# Each school keeps its own academic years and terms: the School Admin creates
# and edits them (Muzadi can do it for any school). Holidays and events belong
# to one school (or to every school when "school" is empty = national holiday).
# ---------------------------------------------------------------------------
CALENDAR_ADMIN_ROLES = ("SUPER_ADMIN", "ADMIN")


def _can_manage_calendar(user):
    return tenancy.is_platform_user(user) or tenancy.user_role(user) in CALENDAR_ADMIN_ROLES


def _owns(request, year):
    """May this user change this academic year? (Old shared years: only Muzadi.)"""
    if _is_platform(request):
        return True
    school = _own_school(request)
    return school is not None and year is not None and year.school_id == school.pk


class CalendarAdminMixin(UserPassesTestMixin):
    raise_exception = True
    permission_denied_message = "Only the School Admin can change academic years and terms."

    def test_func(self):
        return _can_manage_calendar(self.request.user)


# Old name kept for imports elsewhere.
PlatformOnlyMixin = CalendarAdminMixin


def _is_platform(request):
    return tenancy.is_platform_user(request.user)


def _own_school(request):
    return getattr(request, "school", None) or getattr(getattr(request.user, "profile", None), "school", None)


def _school_choices(request):
    if _is_platform(request):
        return School.objects.all().order_by("name")
    school = _own_school(request)
    return School.objects.filter(pk=getattr(school, "pk", None))


def _for_school_or_national(qs, request):
    if _is_platform(request):
        return qs
    return qs.filter(Q(school=_own_school(request)) | Q(school__isnull=True))


class SchoolOwnedMixin:
    """Holidays / events: school staff only see and change their own school's rows."""

    def get_queryset(self):
        qs = super().get_queryset()
        if _is_platform(self.request):
            return qs
        return qs.filter(school=_own_school(self.request))

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if not _is_platform(self.request) and "school" in form.fields:
            del form.fields["school"]
        return form

    def form_valid(self, form):
        if not _is_platform(self.request):
            form.instance.school = _own_school(self.request)
        return super().form_valid(form)


class AcademicYearListView(LoginRequiredMixin, ListView):
    model = AcademicYear
    template_name = 'dashboard/calendar/academic_year_list.html'
    context_object_name = 'academic_years'

    def get_queryset(self):
        qs = AcademicYear.objects.select_related('school').prefetch_related('terms')
        school = _own_school(self.request)
        if school is not None:
            qs = qs.filter(school=school)
        return qs.order_by('-start_date', '-year')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['can_manage'] = _can_manage_calendar(self.request.user)
        context['on_platform'] = _own_school(self.request) is None and _is_platform(self.request)
        return context


class _YearFormMixin:
    model = AcademicYear
    template_name = 'dashboard/calendar/academic_year_form.html'
    success_url = reverse_lazy('academic_year_list')

    def get_form_class(self):
        from mainApp.forms.calendar_forms import AcademicYearForm
        return AcademicYearForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['school'] = _own_school(self.request)
        return kwargs


class AcademicYearCreateView(LoginRequiredMixin, CalendarAdminMixin, _YearFormMixin, CreateView):
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and _own_school(request) is None and not _is_platform(request):
            messages.error(request, "Your account is not linked to a school.")
            return redirect('academic_year_list')
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        from mainApp.calendar_services import create_default_terms
        response = super().form_valid(form)
        if form.cleaned_data.get('create_terms'):
            terms = create_default_terms(self.object)
            if terms:
                messages.success(self.request, f'Academic year {self.object.year} created with Term 1, Term 2 and Term 3. '
                                               'Check the term dates and change them if your school\'s dates differ.')
                return redirect(f"{reverse_lazy('academic_calendar')}?year={self.object.pk}")
        messages.success(self.request, f'Academic year {self.object.year} created.')
        return response


class AcademicYearUpdateView(LoginRequiredMixin, CalendarAdminMixin, _YearFormMixin, UpdateView):
    def get_queryset(self):
        qs = AcademicYear.objects.all()
        if not _is_platform(self.request):
            qs = qs.filter(school=_own_school(self.request))
        return qs

    def form_valid(self, form):
        messages.success(self.request, f'Academic year {form.instance.year} updated.')
        return super().form_valid(form)


class _OwnTermsMixin:
    """Terms of the school's own years only (old shared years: Muzadi only)."""

    def get_queryset(self):
        qs = Term.objects.select_related('academic_year')
        if not _is_platform(self.request):
            qs = qs.filter(academic_year__school=_own_school(self.request))
        return qs

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if 'academic_year' in form.fields and not _is_platform(self.request):
            form.fields['academic_year'].queryset = AcademicYear.objects.filter(school=_own_school(self.request))
        return form


class TermCreateView(LoginRequiredMixin, CalendarAdminMixin, _OwnTermsMixin, CreateView):
    model = Term
    template_name = 'dashboard/calendar/term_form.html'
    fields = [
        'academic_year', 'name', 'short_name', 'order', 'start_date', 'end_date',
        # Marks open / finalized / promotion allowed are per school now
        # (SchoolTermStatus), so the platform form no longer touches them.
        'is_current', 'is_final_term', 'notice'
    ]
    success_url = reverse_lazy('academic_calendar')

    def get_initial(self):
        initial = super().get_initial()
        year_id = self.request.GET.get('year')
        if year_id and str(year_id).isdigit():
            initial['academic_year'] = int(year_id)
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['academic_years'] = self.get_form().fields['academic_year'].queryset.order_by('-start_date')
        context['active_terms'] = self.get_queryset().order_by('-academic_year__start_date', 'order')[:10]
        return context


class HolidayCreateView(LoginRequiredMixin, SchoolOwnedMixin, CreateView):
    model = Holiday
    template_name = 'dashboard/calendar/holiday_form.html'
    fields = [
        'school', 'name', 'holiday_type', 'date', 'end_date', 'academic_year',
        'status', 'description', 'affects_school', 'affects_exams',
        'is_closed_day', 'banner_text'
    ]
    success_url = reverse_lazy('academic_calendar')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['holiday_types'] = HolidayType.objects.all()
        context['academic_years'] = AcademicYear.objects.all()
        context['schools'] = _school_choices(self.request)
        return context


class SchoolEventCreateView(LoginRequiredMixin, SchoolOwnedMixin, CreateView):
    model = SchoolEvent
    template_name = 'dashboard/calendar/event_form.html'
    fields = [
        'school', 'title', 'event_type', 'academic_year', 'start_date', 'end_date',
        'start_time', 'end_time', 'description', 'venue', 'organizer',
        'priority', 'is_public', 'participants', 'color', 'notice'
    ]
    success_url = reverse_lazy('academic_calendar')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['academic_years'] = AcademicYear.objects.all().order_by('-start_date')
        context['schools'] = _school_choices(self.request)
        today = timezone.now().date()
        context['upcoming_events'] = _for_school_or_national(SchoolEvent.objects.filter(
            start_date__gte=today,
            is_public=True
        ), self.request).order_by('start_date', 'start_time')[:10]
        return context


class AcademicCalendarView(LoginRequiredMixin, View):
    template_name = 'dashboard/calendar/calendar.html'

    def get(self, request):
        from mainApp.academic_period import school_current_year

        own = _own_school(request)
        auto_set_current_term(own)

        academic_years = AcademicYear.objects.all().order_by('-start_date')
        if own is not None:
            academic_years = academic_years.filter(Q(school=own) | Q(school__isnull=True))
        year_id = request.GET.get('year')

        if year_id:
            current_year = get_object_or_404(academic_years, id=year_id)
        else:
            current_year = school_current_year(own) if own is not None else (
                AcademicYear.objects.filter(is_active=True).first() or AcademicYear.objects.first())

        context = {
            'academic_years': academic_years,
            'current_year': current_year,
        }

        if not current_year:
            return render(request, self.template_name, context)

        today = timezone.now().date()
        school = getattr(getattr(request.user, 'profile', None), 'school', None)

        terms = current_year.terms.all().order_by('order')

        holidays = current_year.holidays.select_related('holiday_type', 'school').filter(
            Q(school=school) | Q(school__isnull=True),
            affects_school=True
        ).order_by('date')

        all_events = current_year.events.select_related('school').filter(
            Q(school=school) | Q(school__isnull=True),
            is_public=True
        ).order_by('start_date', 'start_time')

        upcoming_events = all_events.filter(start_date__gte=today)[:10]
        upcoming_holidays = holidays.filter(date__gte=today)[:10]
        current_term = terms.filter(is_current=True).first()

        year_months = self.build_year_months(
            academic_year=current_year,
            terms=terms,
            holidays=holidays,
            events=all_events,
            today=today,
            current_term=current_term
        )

        important_notices = []

        for term in terms:
            if getattr(term, 'notice', ''):
                important_notices.append({
                    'label': term.name,
                    'text': term.notice,
                    'color': '#2563EB',
                    'kind': 'term',
                })

        for holiday in holidays:
            if getattr(holiday, 'banner_text', ''):
                important_notices.append({
                    'label': holiday.name,
                    'text': holiday.banner_text,
                    'color': holiday.holiday_type.color if holiday.holiday_type else '#DC2626',
                    'kind': 'holiday',
                })

        for event in all_events:
            if getattr(event, 'notice', ''):
                important_notices.append({
                    'label': event.title,
                    'text': event.notice,
                    'color': event.effective_color,
                    'kind': 'event',
                })

        context.update({
            'terms': terms,
            'current_term': current_term,
            'all_holidays': holidays,
            'all_events': all_events,
            'upcoming_events': upcoming_events,
            'upcoming_holidays': upcoming_holidays,
            'year_months': year_months,
            'today': today,
            'total_terms': terms.count(),
            'total_holidays': holidays.count(),
            'total_events': all_events.count(),
            'today_events_count': all_events.filter(start_date__lte=today, end_date__gte=today).count(),
            'important_notices': important_notices[:10],
        })

        return render(request, self.template_name, context)

    def build_year_months(self, academic_year, terms, holidays, events, today, current_term=None):
        months = []
        if not academic_year.start_date or not academic_year.end_date:
            return months

        start_year = academic_year.start_date.year
        start_month = academic_year.start_date.month

        for i in range(12):
            month_num = ((start_month - 1 + i) % 12) + 1
            year_num = start_year + ((start_month - 1 + i) // 12)

            month_cal = calendar.Calendar(firstweekday=0)
            raw_weeks = month_cal.monthdatescalendar(year_num, month_num)

            weeks = []
            for week in raw_weeks:
                days = []
                for day in week:
                    in_month = (day.month == month_num)
                    in_academic_year = academic_year.start_date <= day <= academic_year.end_date

                    day_terms = [t for t in terms if t.start_date <= day <= t.end_date]
                    day_holidays = [h for h in holidays if h.date <= day <= (h.end_date or h.date)]
                    day_events = [e for e in events if e.start_date <= day <= e.end_date]

                    is_current_term_day = bool(current_term and current_term.start_date <= day <= current_term.end_date)

                    cell_type = None
                    cell_color = ''

                    if day_holidays:
                        holiday = day_holidays[0]
                        cell_type = (holiday.status or 'PUBLIC').lower()
                        cell_color = holiday.holiday_type.color if holiday.holiday_type else '#DC2626'
                    elif day_events:
                        event = day_events[0]
                        cell_type = event.event_type.lower()
                        cell_color = event.effective_color
                    elif day_terms:
                        cell_type = 'term'
                        cell_color = '#2563EB'

                    tooltip_lines = [day.strftime('%A, %d %B %Y')]

                    for term in day_terms:
                        tooltip_lines.append(
                            f"Term: {term.name} ({term.start_date:%d %b %Y} - {term.end_date:%d %b %Y})"
                        )
                        if getattr(term, 'notice', ''):
                            tooltip_lines.append(f"Note: {term.notice}")

                    for holiday in day_holidays:
                        end_text = holiday.end_date.strftime('%d %b %Y') if holiday.end_date else holiday.date.strftime('%d %b %Y')
                        status_text = 'Closed Day' if getattr(holiday, 'is_closed_day', False) else 'Info Only'
                        tooltip_lines.append(
                            f"Holiday: {holiday.name} ({holiday.date:%d %b %Y} - {end_text}) | {status_text}"
                        )
                        if getattr(holiday, 'banner_text', ''):
                            tooltip_lines.append(f"Note: {holiday.banner_text}")

                    for event in day_events:
                        tooltip_lines.append(
                            f"Event: {event.title} ({event.start_date:%d %b %Y} - {event.end_date:%d %b %Y})"
                        )
                        if event.venue:
                            tooltip_lines.append(f"Venue: {event.venue}")
                        if getattr(event, 'notice', ''):
                            tooltip_lines.append(f"Note: {event.notice}")

                    days.append({
                        'date': day,
                        'day': day.day,
                        'in_month': in_month,
                        'in_academic_year': in_academic_year,
                        'is_today': day == today,
                        'is_weekend': day.weekday() >= 5,
                        'terms': day_terms,
                        'holidays': day_holidays,
                        'events': day_events,
                        'cell_type': cell_type,
                        'cell_color': cell_color,
                        'has_items': bool(day_terms or day_holidays or day_events),
                        'is_current_term_day': is_current_term_day,
                        'tooltip': "\n".join(tooltip_lines),
                    })

                weeks.append(days)

            months.append({
                'name': calendar.month_name[month_num],
                'month': month_num,
                'year': year_num,
                'weeks': weeks,
            })

        return months
    
class CalendarEventsView(LoginRequiredMixin, View):
    def get(self, request):
        start_date = request.GET.get('start')
        end_date = request.GET.get('end')
        year_id = request.GET.get('year_id')
        events = []

        if year_id:
            current_year = get_object_or_404(AcademicYear, id=year_id)
        else:
            current_year = AcademicYear.objects.filter(is_active=True).first()

        if not current_year:
            return JsonResponse(events, safe=False)

        school = getattr(getattr(request.user, 'profile', None), 'school', None)

        if start_date and end_date:
            try:
                start = datetime.fromisoformat(start_date.replace('Z', '+00:00')).date()
                end = datetime.fromisoformat(end_date.replace('Z', '+00:00')).date()

                for term in current_year.terms.filter(start_date__lte=end, end_date__gte=start):
                    events.append({
                        'id': f'term_{term.id}',
                        'title': f'📘 {term.name}',
                        'start': term.start_date.isoformat(),
                        'end': (term.end_date + timedelta(days=1)).isoformat(),
                        'color': '#2563EB',
                        'allDay': True,
                        'type': 'term',
                        'description': f'{term.name} - {current_year.year}',
                    })

                holidays = current_year.holidays.select_related('holiday_type').filter(
                    Q(school=school) | Q(school__isnull=True),
                    date__lte=end,
                    affects_school=True
                )

                for holiday in holidays:
                    holiday_end = holiday.end_date or holiday.date
                    if holiday_end >= start:
                        events.append({
                            'id': f'holiday_{holiday.id}',
                            'title': f'🎉 {holiday.name}',
                            'start': holiday.date.isoformat(),
                            'end': (holiday_end + timedelta(days=1)).isoformat(),
                            'color': holiday.holiday_type.color if holiday.holiday_type else '#DC2626',
                            'allDay': True,
                            'type': holiday.status.lower(),
                            'description': holiday.description or holiday.name,
                        })

                school_events = current_year.events.filter(
                    Q(school=school) | Q(school__isnull=True),
                    start_date__lte=end,
                    end_date__gte=start,
                    is_public=True
                )

                for event in school_events:
                    start_value = f"{event.start_date.isoformat()}T{event.start_time.isoformat()}" if event.start_time else event.start_date.isoformat()
                    end_value = f"{event.end_date.isoformat()}T{event.end_time.isoformat()}" if event.end_time else (event.end_date + timedelta(days=1)).isoformat()

                    events.append({
                        'id': f'event_{event.id}',
                        'title': event.title,
                        'start': start_value,
                        'end': end_value,
                        'color': event.effective_color,
                        'allDay': not (event.start_time or event.end_time),
                        'type': event.event_type.lower(),
                        'description': event.description,
                        'venue': event.venue,
                        'organizer': event.organizer,
                    })
            except Exception:
                pass

        return JsonResponse(events, safe=False)


class SetCurrentTermView(LoginRequiredMixin, CalendarAdminMixin, View):
    def post(self, request):
        term_id = request.POST.get('term_id')
        if not term_id or not str(term_id).isdigit():
            messages.error(request, 'Invalid request')
            return redirect('academic_calendar')

        term = get_object_or_404(Term.objects.select_related('academic_year'), id=term_id)
        if not _owns(request, term.academic_year):
            messages.error(request, 'You can only change your own school\'s terms.')
            return redirect('academic_calendar')
        term.is_current = True
        term.save()   # unmarks the school's other terms and updates the school's current term

        messages.success(request, f'{term.name} {term.academic_year.year} is now the current term')
        return redirect(f"{reverse_lazy('academic_calendar')}?year={term.academic_year_id}")


class SetActiveAcademicYearView(LoginRequiredMixin, CalendarAdminMixin, View):
    def post(self, request):
        year_id = request.POST.get('year_id')
        year = AcademicYear.objects.filter(id=year_id).first() if str(year_id or '').isdigit() else None
        if year is None or not _owns(request, year):
            return JsonResponse({'success': False, 'error': 'Academic year not found'})
        year.is_active = True
        year.save()   # one active year per school; the school's current year follows
        return JsonResponse({'success': True, 'message': f'{year.year} is now active'})


class AcademicYearDeleteView(LoginRequiredMixin, CalendarAdminMixin, DeleteView):
    model = AcademicYear
    success_url = reverse_lazy('academic_year_list')

    def get_queryset(self):
        qs = AcademicYear.objects.all()
        if not _is_platform(self.request):
            qs = qs.filter(school=_own_school(self.request))
        return qs

    def form_valid(self, form):
        from django.db.models import ProtectedError
        year = self.object.year
        try:
            self.object.delete()
        except ProtectedError:
            messages.error(self.request, f'{year} already has fees, marks or report cards, so it can\'t be deleted.')
            return HttpResponseRedirect(self.success_url)
        messages.success(self.request, f'Academic year {year} deleted.')
        return HttpResponseRedirect(self.success_url)


def auto_set_current_term(school=None):
    """Mark the term running today as current, inside the school's active year."""
    from mainApp.academic_period import school_current_year

    if school is None:
        return None
    today = timezone.now().date()
    active_year = school_current_year(school)
    if not active_year or active_year.school_id != school.pk:
        return None

    current_term = active_year.terms.filter(start_date__lte=today, end_date__gte=today).first()
    if current_term and not current_term.is_current:
        current_term.is_current = True
        current_term.save()

    return current_term


class ExportCalendarPDFView(LoginRequiredMixin, View):
    def get(self, request):
        from mainApp.academic_period import school_current_year

        own = _own_school(request)
        years = AcademicYear.objects.all()
        if own is not None:
            years = years.filter(Q(school=own) | Q(school__isnull=True))
        year_id = request.GET.get('year')
        if year_id:
            current_year = get_object_or_404(years, id=year_id)
        else:
            current_year = school_current_year(own) if own is not None else (
                AcademicYear.objects.filter(is_active=True).first() or AcademicYear.objects.first())

        if not current_year:
            messages.error(request, "No academic year found.")
            return redirect('academic_calendar')

        school = getattr(getattr(request.user, 'profile', None), 'school', None)
        today = timezone.now().date()

        terms = current_year.terms.all().order_by('order')
        holidays = current_year.holidays.select_related('holiday_type', 'school').filter(
            Q(school=school) | Q(school__isnull=True),
            affects_school=True
        ).order_by('date')
        all_events = current_year.events.select_related('school').filter(
            Q(school=school) | Q(school__isnull=True),
            is_public=True
        ).order_by('start_date', 'start_time')
        current_term = terms.filter(is_current=True).first()

        planner_builder = AcademicCalendarView()
        year_months = planner_builder.build_year_months(
            academic_year=current_year,
            terms=terms,
            holidays=holidays,
            events=all_events,
            today=today,
            current_term=current_term
        )

        html_string = render_to_string(
            'dashboard/calendar/calendar_year_pdf.html',
            {
                'current_year': current_year,
                'terms': terms,
                'all_holidays': holidays,
                'all_events': all_events,
                'current_term': current_term,
                'year_months': year_months,
                'today': today,
                'school': school,
                'generated_by': request.user.get_full_name() or request.user.username,
                'generated_at': timezone.now(),
            }
        )

        html = HTML(string=html_string, base_url=request.build_absolute_uri('/'))
        pdf = html.write_pdf(
            stylesheets=[
                CSS(string='@page { size: A3 landscape; margin: 10mm; }')
            ]
        )

        response = HttpResponse(pdf, content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename="academic-year-planner-{current_year.year}.pdf"'
        return response


class TermUpdateView(LoginRequiredMixin, CalendarAdminMixin, _OwnTermsMixin, UpdateView):
    model = Term
    template_name = 'dashboard/calendar/term_form.html'
    fields = [
        'academic_year', 'name', 'short_name', 'order', 'start_date', 'end_date',
        # Marks open / finalized / promotion allowed are per school now
        # (SchoolTermStatus), so the platform form no longer touches them.
        'is_current', 'is_final_term', 'notice'
    ]
    success_url = reverse_lazy('academic_calendar')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['academic_years'] = context['form'].fields['academic_year'].queryset.order_by('-start_date')
        context['active_terms'] = self.get_queryset().order_by('-academic_year__start_date', 'order')[:10]
        return context

    def form_valid(self, form):
        messages.success(self.request, 'Term updated successfully.')
        return super().form_valid(form)


class TermDeleteView(LoginRequiredMixin, CalendarAdminMixin, _OwnTermsMixin, DeleteView):
    model = Term
    success_url = reverse_lazy('academic_calendar')

    def form_valid(self, form):
        from django.db.models import ProtectedError
        term_name = self.object.name
        try:
            self.object.delete()
        except ProtectedError:
            messages.error(self.request, f'{term_name} already has fees, marks or report cards, so it can\'t be deleted.')
            return HttpResponseRedirect(self.success_url)
        messages.success(self.request, f'Term "{term_name}" deleted.')
        return HttpResponseRedirect(self.success_url)


class HolidayUpdateView(LoginRequiredMixin, SchoolOwnedMixin, UpdateView):
    model = Holiday
    template_name = 'dashboard/calendar/holiday_form.html'
    fields = [
        'school', 'name', 'holiday_type', 'date', 'end_date', 'academic_year',
        'status', 'description', 'affects_school', 'affects_exams',
        'is_closed_day', 'banner_text'
    ]
    success_url = reverse_lazy('academic_calendar')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['holiday_types'] = HolidayType.objects.all()
        context['academic_years'] = AcademicYear.objects.all().order_by('-start_date')
        context['schools'] = _school_choices(self.request)
        return context

    def form_valid(self, form):
        messages.success(self.request, 'Holiday updated successfully.')
        return super().form_valid(form)


class HolidayDeleteView(LoginRequiredMixin, SchoolOwnedMixin, DeleteView):
    model = Holiday
    success_url = reverse_lazy('academic_calendar')

    def delete(self, request, *args, **kwargs):
        self.object = self.get_object()
        holiday_name = self.object.name
        self.object.delete()
        messages.success(request, f'Holiday "{holiday_name}" deleted successfully.')
        return HttpResponseRedirect(self.success_url)


class SchoolEventUpdateView(LoginRequiredMixin, SchoolOwnedMixin, UpdateView):
    model = SchoolEvent
    template_name = 'dashboard/calendar/event_form.html'
    fields = [
        'school', 'title', 'event_type', 'academic_year', 'start_date', 'end_date',
        'start_time', 'end_time', 'description', 'venue', 'organizer',
        'priority', 'is_public', 'participants', 'color', 'notice'
    ]
    success_url = reverse_lazy('academic_calendar')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['academic_years'] = AcademicYear.objects.all().order_by('-start_date')
        context['schools'] = _school_choices(self.request)
        today = timezone.now().date()
        context['upcoming_events'] = _for_school_or_national(SchoolEvent.objects.filter(
            start_date__gte=today,
            is_public=True
        ), self.request).order_by('start_date', 'start_time')[:10]
        return context

    def form_valid(self, form):
        messages.success(self.request, 'Event updated successfully.')
        return super().form_valid(form)


class SchoolEventDeleteView(LoginRequiredMixin, SchoolOwnedMixin, DeleteView):
    model = SchoolEvent
    success_url = reverse_lazy('academic_calendar')

    def delete(self, request, *args, **kwargs):
        self.object = self.get_object()
        event_title = self.object.title
        self.object.delete()
        messages.success(request, f'Event "{event_title}" deleted successfully.')
        return HttpResponseRedirect(self.success_url)