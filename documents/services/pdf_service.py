from dataclasses import dataclass

from django.utils import timezone
from django.utils.text import slugify

from documents.services.engine_dispatcher import dispatch_pdf
from documents.services.source_resolver import build_document_data


@dataclass
class PDFResult:
    content: bytes
    filename: str
    doc: object


class PDFService:

    @staticmethod
    def generate(*, company, source, pk, base_url=None) -> PDFResult:
        data = build_document_data(company, source, pk)
        config, doc = data["config"], data["doc"]

        context = {
            "doc": doc,
            "items": data["items"],
            "company": company,
            "config": config,
            "generated_at": timezone.localtime(),
            "doc_title": config["label"],
            "doc_number": str(doc),
        }

        builder = config.get("context_builder")
        if builder:
            context.update(builder(company=company, doc=doc, items=data["items"]))

        content = dispatch_pdf(config=config, context=context, base_url=base_url)

        number = slugify(str(context["doc_number"])) or str(doc.pk)
        filename = f"{slugify(context['doc_title']) or 'document'}-{number}.pdf"
        return PDFResult(content=content, filename=filename, doc=doc)