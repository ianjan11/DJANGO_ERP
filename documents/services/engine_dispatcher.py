
from documents.registry import PDF_ENGINES

from documents.renderers.weasyprint_renderer import render_pdf


def dispatch_pdf(config, context, base_url=None):

    engine = config["engine"]

    if engine == PDF_ENGINES["WEASYPRINT"]:

        return render_pdf(
            template_name=config["template"],
            context=context,
            base_url=base_url,
        )

    # elif engine == PDF_ENGINES["REPORTLAB"]:
    #
    #     return render_report(
    #         builder=config["builder"],
    #         context=context,
    #     )

    raise ValueError(f"Unsupported PDF engine: {engine}")
