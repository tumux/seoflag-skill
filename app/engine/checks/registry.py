from app.engine.checks.basic import check_h1, check_https, check_image_alts, check_meta_description, check_title, check_viewport
from app.engine.checks.content import check_link_profile, check_text_html_ratio, check_word_count
from app.engine.checks.indexing import check_canonical, check_meta_robots, check_robots_txt, check_sitemap
from app.engine.checks.social import check_open_graph, check_twitter_card
from app.engine.checks.structure import check_favicon, check_heading_hierarchy, check_lang, check_structured_data

ALL_CHECKS = [
    # free
    check_title, check_meta_description, check_h1, check_https, check_viewport, check_image_alts,
    # paid
    check_heading_hierarchy, check_canonical, check_meta_robots, check_robots_txt, check_sitemap,
    check_open_graph, check_twitter_card, check_structured_data, check_lang, check_favicon,
    check_word_count, check_text_html_ratio, check_link_profile,
]
