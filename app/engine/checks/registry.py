from app.engine.checks.agents import check_agent_readiness, check_bing_access
from app.engine.checks.ai import check_ai_crawlers, check_ai_snippet_directives, check_llms_txt
from app.engine.checks.address import check_redirects, check_url_readability
from app.engine.checks.basic import check_h1, check_https, check_image_alts, check_meta_description, check_title, check_viewport
from app.engine.checks.geo import check_answer_first, check_entity_definition, check_extractable_structure, check_fact_density
from app.engine.checks.images import check_js_images
from app.engine.checks.javascript import check_js_dependency
from app.engine.checks.content import check_link_profile, check_text_html_ratio, check_word_count
from app.engine.checks.media import check_image_optimization
from app.engine.checks.international import check_hreflang
from app.engine.checks.local import check_local_business
from app.engine.checks.server import check_mixed_content, check_server_headers, check_soft_404, check_url_variants
from app.engine.checks.indexing import check_canonical, check_meta_robots, check_robots_txt, check_sitemap
from app.engine.checks.social import check_open_graph, check_twitter_card
from app.engine.checks.structure import check_favicon, check_heading_hierarchy, check_lang, check_structured_data
from app.engine.checks.trust import check_trust_signals

ALL_CHECKS = [
    # free
    check_title, check_meta_description, check_h1, check_https, check_viewport, check_image_alts,
    check_mixed_content, check_url_variants, check_soft_404, check_server_headers, check_hreflang, check_local_business,
    # free, AI readiness (own section in the report)
    check_ai_crawlers, check_ai_snippet_directives, check_llms_txt, check_bing_access, check_agent_readiness,
    # paid
    check_heading_hierarchy, check_canonical, check_meta_robots, check_robots_txt, check_sitemap,
    check_open_graph, check_twitter_card, check_structured_data, check_lang, check_favicon,
    check_word_count, check_text_html_ratio, check_link_profile, check_js_images, check_js_dependency,
    check_url_readability, check_redirects, check_image_optimization, check_trust_signals,
    check_answer_first, check_extractable_structure, check_fact_density, check_entity_definition,
]
