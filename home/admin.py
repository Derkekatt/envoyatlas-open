from django.utils.translation import gettext, gettext_lazy
from django.contrib import admin
from django.conf import settings
from django.utils.text import format_lazy
from copy import copy

admin.site.site_header = format_lazy('{}{}', settings.SITE_NAME, gettext_lazy(' – administrasjon'))
admin.site.site_title = settings.SITE_NAME
admin.site.index_title = gettext_lazy('Dataadministrasjon')

from .models import MapTemplate, Party, StartSetup
from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.core.exceptions import ValidationError

from .account_models import AccountRestriction
from .account_security import active_restriction, restrict_account, validate_restriction


ADMIN_MODEL_NAMES = {
    "maptemplate": (gettext_lazy("kartmal"), gettext_lazy("kartmaler")),
    "startsetup": (gettext_lazy("startoppsett"), gettext_lazy("starting setups")),
    "party": (gettext_lazy("parti"), gettext_lazy("partier")),
}
ADMIN_FIELD_LABELS = {
    "id": "ID", "name": gettext_lazy("Navn"), "owner": gettext_lazy("Eier"),
    "is_shared": gettext_lazy("Publisert"), "is_builtin": gettext_lazy("Offisiell"),
    "is_official": gettext_lazy("Offisielt parti"), "is_test": gettext_lazy("Testparti"),
    "description": gettext_lazy("Beskrivelse"), "archived_at": gettext_lazy("Arkivert"),
    "published_data": gettext_lazy("Publiserte data"), "attribution": gettext_lazy("Kildehenvisning"),
    "map_data": gettext_lazy("Kartdata"), "geometry_data": gettext_lazy("Geometridata"),
    "editor_state": gettext_lazy("Redigeringstilstand"), "source_image": gettext_lazy("Originalbilde"),
    "created_at": gettext_lazy("Opprettet"), "updated_at": gettext_lazy("Sist oppdatert"),
    "map_name": gettext_lazy("Kartnavn"), "status": gettext_lazy("Status"),
    "created_by": gettext_lazy("Opprettet av"),
}
ADMIN_STATUS_LABELS = {
    "waiting": gettext_lazy("Venter på start"), "running": gettext_lazy("Pågår"),
    "finished": gettext_lazy("Avsluttet"), "cancelled": gettext_lazy("Avlyst"),
}


class LocalizedBooleanFilter(admin.BooleanFieldListFilter):
    def __init__(self, field, request, params, model, model_admin, field_path):
        super().__init__(field, request, params, model, model_admin, field_path)
        self.title = ADMIN_FIELD_LABELS.get(field.name, self.title)


class LocalizedAdminMixin:
    """Localise Django admin presentation without altering model/schema metadata."""
    def __init__(self, model, admin_site):
        super().__init__(model, admin_site)
        self._localized_columns = {}
        names = ADMIN_MODEL_NAMES.get(model._meta.model_name)
        if names:
            # This copy belongs only to this ModelAdmin. Django's model state,
            # migration detection and stored content remain unchanged.
            self.opts = copy(self.opts)
            self.opts.verbose_name, self.opts.verbose_name_plural = names

    def get_queryset(self, request):
        """Without maps and positions: they are megabytes each, and a list has a
        hundred rows. What a form shows of them is read when it is asked for."""
        return super().get_queryset(request).defer(
            *(field.name for field in self.model._meta.fields if field.get_internal_type() == "JSONField"))

    def get_form(self, request, obj=None, change=False, **kwargs):
        form = super().get_form(request, obj, change=change, **kwargs)
        # AdminReadonlyField also reads these labels, including readonly FKs.
        form._meta.labels = {**(form._meta.labels or {}), **ADMIN_FIELD_LABELS}
        for name, field in form.base_fields.items():
            if name in ADMIN_FIELD_LABELS:
                field.label = ADMIN_FIELD_LABELS[name]
        return form

    def get_list_display(self, request):
        columns = []
        for name in super().get_list_display(request):
            if name not in ADMIN_FIELD_LABELS:
                columns.append(name)
                continue
            if name in self._localized_columns:
                columns.append(self._localized_columns[name])
                continue
            def value(obj, field_name=name):
                result = getattr(obj, field_name)
                return ADMIN_STATUS_LABELS.get(result, result) if field_name == "status" else result
            value.__name__ = name
            value.short_description = ADMIN_FIELD_LABELS[name]
            value.admin_order_field = name
            field = self.model._meta.get_field(name)
            if field.get_internal_type() in {"BooleanField", "NullBooleanField"}:
                value.boolean = True
            self._localized_columns[name] = value
            columns.append(value)
        return columns

    def get_changelist_instance(self, request):
        result = super().get_changelist_instance(request)
        result.opts = self.opts
        result.title = gettext("Administrer %(models)s") % {"models": self.opts.verbose_name_plural}
        return result

    def get_list_filter(self, request):
        filters = []
        for field_name in super().get_list_filter(request):
            if isinstance(field_name, str) and field_name in ADMIN_FIELD_LABELS and self.model._meta.get_field(field_name).get_internal_type() == "BooleanField":
                filters.append((field_name, LocalizedBooleanFilter))
            else:
                filters.append(field_name)
        return filters


_original_app_list = admin.site.get_app_list


def localized_admin_app_list(request, app_label=None):
    apps = _original_app_list(request, app_label)
    for app in apps:
        if app["app_label"] == "home":
            for model in app["models"]:
                names = ADMIN_MODEL_NAMES.get(model["object_name"].lower())
                if names:
                    model["name"] = str(names[1]).capitalize()
    return apps


admin.site.get_app_list = localized_admin_app_list


@admin.register(MapTemplate)
class MapTemplateAdmin(LocalizedAdminMixin, admin.ModelAdmin):
	list_display = ("name", "id", "is_builtin", "updated_at")
	search_fields = ("name",)
	list_filter = ("is_builtin",)


class OfficialStatusAdmin(LocalizedAdminMixin, admin.ModelAdmin):
    """Mark real content; never create fake games or edit frozen game data."""
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StartSetup)
class StartSetupOfficialAdmin(OfficialStatusAdmin):
    list_display = ("name", "owner", "is_builtin", "updated_at")
    fields = ("name", "owner", "map_name", "is_builtin")
    readonly_fields = ("name", "owner", "map_name")
    search_fields = ("name",)


@admin.register(Party)
class PartyOfficialAdmin(OfficialStatusAdmin):
    list_display = ("name", "status", "is_official", "is_test")
    fields = ("name", "owner", "status_label", "is_test", "is_official")
    readonly_fields = ("name", "owner", "status_label", "is_test")
    search_fields = ("name",)

    @admin.display(description=gettext_lazy("Status"))
    def status_label(self, obj):
        return ADMIN_STATUS_LABELS.get(obj.status, obj.status)


class RestrictionForm(forms.ModelForm):
    class Meta:
        model = AccountRestriction
        fields = ("user", "kind", "reason", "expires_at")

    def clean(self):
        values = super().clean()
        if values.get("user") and values.get("kind"):
            validate_restriction(user=values["user"], actor=self.actor, kind=values["kind"],
                                 expires_at=values.get("expires_at"))
        return values


@admin.register(AccountRestriction)
class AccountRestrictionAdmin(LocalizedAdminMixin, admin.ModelAdmin):
    list_display = ("user", "kind", "reason", "expires_at", "is_currently_active", "created_by")
    search_fields = ("user__username", "reason")
    list_filter = ("kind",)
    readonly_fields = ("created_by", "updated_at")
    fields = ("user", "kind", "reason", "expires_at", "created_by", "updated_at")
    actions = None

    @admin.display(boolean=True, description=gettext_lazy('Aktiv sperre'))
    def is_currently_active(self, obj):
        return obj.active

    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser

    def get_readonly_fields(self, request, obj=None):
        return self.readonly_fields + (("user",) if obj else ())

    def get_form(self, request, obj=None, **kwargs):
        actor = request.user

        class RequestRestrictionForm(RestrictionForm):
            pass

        RequestRestrictionForm.actor = actor
        kwargs["form"] = RequestRestrictionForm
        return super().get_form(request, obj, **kwargs)

    def save_model(self, request, obj, form, change):
        saved = restrict_account(user=obj.user, actor=request.user, kind=obj.kind,
                                 reason=obj.reason, expires_at=obj.expires_at)
        obj.pk = saved.pk
        obj.created_by = saved.created_by
        obj._state.adding = False

    def delete_model(self, request, obj):
        from .moderation_service import revoke_account_restriction
        revoke_account_restriction(actor=request.user, restriction=obj,
                                    reason=gettext('Kontosperren ble opphevet i Django-administrasjonen.'))

    def delete_queryset(self, request, queryset):
        for obj in queryset:
            self.delete_model(request, obj)


# Keep Django's familiar user editor, while blocking accidental loss of the
# current/last administrator through its separate is_active/superuser controls.
class SafeUserAdmin(UserAdmin):
    def has_change_permission(self, request, obj=None):
        if obj and obj.is_superuser and not request.user.is_superuser:
            return False
        return super().has_change_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        if not request.user.is_superuser:
            return tuple(fields) + ("is_active", "is_superuser", "is_staff", "groups", "user_permissions")
        return fields

    def get_form(self, request, obj=None, **kwargs):
        base = super().get_form(request, obj, **kwargs)

        class SafeUserForm(base):
            def clean(self):
                values = super().clean()
                losing_admin = obj and obj.is_superuser and (
                    not values.get("is_active", obj.is_active)
                    or not values.get("is_staff", obj.is_staff)
                    or not values.get("is_superuser", obj.is_superuser))
                if losing_admin:
                    if obj.pk == request.user.pk:
                        raise ValidationError(gettext('Du kan ikke deaktivere eller fjerne dine egne administratorrettigheter.'))
                    others = get_user_model().objects.filter(is_superuser=True, is_staff=True, is_active=True).exclude(pk=obj.pk)
                    if not any(active_restriction(user) is None for user in others):
                        raise ValidationError(gettext('Den siste aktive administratorkontoen må beholdes.'))
                return values

        return SafeUserForm

    def has_delete_permission(self, request, obj=None):
        # Accounts are moderated; deleting them cascades private source data.
        return False


admin.site.unregister(get_user_model())
admin.site.register(get_user_model(), SafeUserAdmin)
