from django.conf import settings

from apps.templates_app.models import DocumentTemplate, TemplateBlock


def write_block(template, block, *, update_existing=False):
    if update_existing:
        TemplateBlock.objects.update_or_create(template=template, key=block["key"], defaults=block)
        return
    saved, created = TemplateBlock.objects.get_or_create(template=template, key=block["key"], defaults=block)
    # Adopt the corrected name/bar variable only in untouched starter signatures.
    # A prepared or edited template, and every existing draft, keeps its wording.
    if (
        not created and block.get("block_type") == "signature"
        and template.source_kind == "database" and not template.created_from_example
        and not (template.metadata or {}).get("is_locally_edited")
        and "{{ advocate_name_and_bar }}" in block["body"]
        and saved.body == block["body"].replace("{{ advocate_name_and_bar }}", "{{ advocate_name }}")
    ):
        saved.body = block["body"]
        saved.save(update_fields=["body"])


def update_template_metadata(template, values, *, update_existing=False):
    if not update_existing:
        return
    changed = []
    for field, value in values.items():
        if getattr(template, field) != value:
            setattr(template, field, value)
            changed.append(field)
    if changed:
        template.save(update_fields=[*changed, "updated_at"])


def seed_templates(*, update_existing=False):
    signature_body = (settings.CONTENT_LIBRARY_DIR / "docx-snippets/_shared/blocks/starter-signature.jinja").read_text(encoding="utf-8").strip()
    answer_defaults = {
        "title": "Answer and Counterclaims",
        "kind": "answer_counterclaims",
        "description": "Respond to eviction complaint and preserve defenses or counterclaims.",
        "goal": "Respond to an eviction complaint and preserve defenses/counterclaims.",
        "negative_goal": "Do not use when the user only needs a short procedural motion.",
        "aliases": ["answer eviction", "counterclaims", "respond to complaint", "preserve defenses"],
        "jurisdiction": "Cleveland Municipal Court - Housing Division",
        "metadata": {"fit": "Best match", "page_limit": None},
    }
    answer, _created = DocumentTemplate.objects.get_or_create(
        slug="answer-counterclaims-cleveland",
        defaults=answer_defaults,
    )
    update_template_metadata(answer, answer_defaults, update_existing=update_existing)
    blocks = [
        {
            "key": "caption",
            "label": "Court caption",
            "block_type": "caption",
            "order": 10,
            "body": "{{ court }}\n{{ plaintiff }} v. {{ defendant }}\nCase No. {{ case_number }}",
            "ai_fill_mode": "deterministic",
        },
        {
            "key": "facts",
            "label": "Facts",
            "block_type": "facts",
            "order": 20,
            "body": "Defendant states the following facts based on the selected record.",
            "ai_fill_mode": "constrained_generation",
        },
        {
            "key": "disputed-rent-ledger",
            "label": "Disputed rent ledger",
            "block_type": "optional_clause",
            "order": 30,
            "body": "Defendant disputes the amount claimed and preserves all defenses related to payments, credits, and ledger accuracy.",
            "required": False,
            "selection_rule": {"fact_slugs": ["rent-dispute"]},
            "supporting_sources": ["LegalServer intake notes"],
        },
        {
            "key": "habitability",
            "label": "Habitability and repairs",
            "block_type": "optional_clause",
            "order": 40,
            "body": "Defendant states that serious repair issues existed before filing, including water intrusion, mold concerns, and repeated repair requests.",
            "required": False,
            "selection_rule": {"fact_slugs": ["repair-issues", "habitability-defense"]},
            "supporting_sources": ["LegalServer notes", "Housing Litigation Guide"],
        },
        {
            "key": "rental-assistance",
            "label": "Pending rental assistance",
            "block_type": "optional_clause",
            "order": 50,
            "body": "Defendant asks that any pending rental assistance be considered before any displacement order is entered.",
            "required": False,
            "selection_rule": {"fact_slugs": ["rental-assistance"]},
            "supporting_sources": ["Uploaded assistance confirmation"],
        },
        {
            "key": "relief",
            "label": "Prayer for relief",
            "block_type": "relief",
            "order": 90,
            "body": "Defendant requests dismissal, reduction or offset of any claimed balance as appropriate, time for rental assistance, and any further relief that is just and proper.",
        },
        {
            "key": "signature",
            "label": "Signature block",
            "block_type": "signature",
            "order": 100,
            "body": signature_body,
            "ai_fill_mode": "deterministic",
        },
    ]
    for block in blocks:
        write_block(answer, block, update_existing=update_existing)

    motion_defaults = {
        "title": "Motion for Continuance",
        "kind": "motion",
        "description": "Request more time for rental assistance, evidence gathering, or counsel review.",
        "goal": "Ask the court to postpone or continue a scheduled hearing, deadline, or proceeding.",
        "negative_goal": "Do not seek dismissal, judgment, or merits resolution unless separately requested.",
        "aliases": ["continue hearing", "postpone hearing", "more time", "adjournment"],
        "jurisdiction": "Cleveland Municipal Court - Housing Division",
        "metadata": {"fit": "Recommended"},
    }
    motion, _created = DocumentTemplate.objects.get_or_create(
        slug="motion-continuance-cleveland",
        defaults=motion_defaults,
    )
    update_template_metadata(motion, motion_defaults, update_existing=update_existing)
    motion_blocks = [
        {
            "key": "motion-body",
            "label": "Motion body",
            "block_type": "argument",
            "order": 10,
            "body": "Defendant respectfully requests a continuance because additional time is needed to review documents, resolve disputed rent issues, and permit rental assistance processing.",
            "ai_fill_mode": "constrained_generation",
        },
        {
            "key": "motion-signature",
            "label": "Signature block",
            "block_type": "signature",
            "order": 90,
            "body": signature_body,
            "ai_fill_mode": "deterministic",
        },
    ]
    for block in motion_blocks:
        write_block(motion, block, update_existing=update_existing)

    shell, _created = DocumentTemplate.objects.get_or_create(
        slug="novel-motion-shell",
        defaults={
            "title": "Novel Motion Shell",
            "kind": "shell",
            "description": "Court-specific pleading shell for drafting from scratch with section-level generation.",
            "jurisdiction": "",
            "metadata": {"fit": "Draft from scratch"},
        },
    )
    shell_blocks = [
        ("Caption", "{{ court }}\n{{ plaintiff }} v. {{ defendant }}\nCase No. {{ case_number }}"),
        ("Facts", "Facts section to be completed."),
        ("Argument", "Argument section to be completed."),
        ("Prayer for Relief", "Prayer for Relief section to be completed."),
        ("Signature", signature_body),
    ]
    for index, (block, body) in enumerate(shell_blocks, start=1):
        block_type = "relief" if block == "Prayer for Relief" else "signature" if block == "Signature" else "argument" if block == "Argument" else block.lower().split()[0]
        write_block(
            shell,
            {
                "key": block.lower().replace(" ", "-"),
                "label": block,
                "block_type": block_type,
                "order": index * 10,
                "body": body,
                "ai_fill_mode": "constrained_generation" if block in {"Facts", "Argument", "Prayer for Relief"} else "deterministic",
            },
            update_existing=update_existing,
        )
