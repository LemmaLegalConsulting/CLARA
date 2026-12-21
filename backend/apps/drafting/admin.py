from uuid import UUID

from django.contrib import admin

from apps.drafting.models import (
    ComponentVersion,
    DocumentComponent,
    DraftDocument,
    DraftExportReview,
    DraftingSession,
    DraftOperation,
    PackageRelationship,
)


@admin.register(DraftingSession)
class DraftingSessionAdmin(admin.ModelAdmin):
    list_display = ("id", "mode", "matter", "template", "status", "updated_at")
    list_filter = ("mode", "status")
    search_fields = ("matter__client_name", "matter__external_id", "instructions")


@admin.register(DraftDocument)
class DraftDocumentAdmin(admin.ModelAdmin):
    list_display = ("id", "title", "session", "updated_at")
    search_fields = ("title", "plain_text")


class ComponentVersionInline(admin.TabularInline):
    model = ComponentVersion
    extra = 0
    readonly_fields = ("sequence", "origin", "instruction", "body", "structured_content", "created_at")
    can_delete = False
    ordering = ("-sequence",)


@admin.register(DocumentComponent)
class DocumentComponentAdmin(admin.ModelAdmin):
    list_display = ("id", "document", "stable_key", "component_type", "position", "removed_at")
    list_filter = ("component_type",)
    search_fields = ("stable_key", "label", "document__title")
    inlines = [ComponentVersionInline]


@admin.register(DraftOperation)
class DraftOperationAdmin(admin.ModelAdmin):
    list_display = ("id", "document", "operation_type", "target_component", "status", "origin", "created_at")
    list_filter = ("operation_type", "status", "origin")
    search_fields = ("document__title", "rationale")
    readonly_fields = ("created_at", "resolved_at", "result")


@admin.register(PackageRelationship)
class PackageRelationshipAdmin(admin.ModelAdmin):
    list_display = ("id", "source_document", "relationship_type", "target_document", "created_at")
    list_filter = ("relationship_type",)
    search_fields = ("source_document__title", "target_document__title")


@admin.register(DraftExportReview)
class DraftExportReviewAdmin(admin.ModelAdmin):
    list_display = ("reference", "draft", "reviewer", "draft_revision", "session_revision", "created_at")
    readonly_fields = ("reference", "draft", "reviewer", "draft_revision", "session_revision", "content_sha256", "created_at")
    search_fields = ("draft__title", "reviewer__username", "content_sha256")

    def get_search_results(self, request, queryset, search_term):
        try:
            reference = UUID(search_term.strip())
        except ValueError:
            return super().get_search_results(request, queryset, search_term)
        return queryset.filter(reference=reference), False

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
