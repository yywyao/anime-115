"""Distribution policy for local catalog data with unreviewed terms."""

PUBLIC_SEED_FILES = frozenset({'seed/update-manifest.json'})
LOCAL_SEED_FILES = frozenset({
    'catalog.sqlite',
    'ai-reviewed-links.json',
    'bangumi-zh-hans.json',
    'tmdb-japanese-logos.json',
    'tmdb-japanese-posters.json',
    'tmdb-logo-scopes.json',
    'tmdb-original-titles.json',
})


def may_distribute_seed(path):
    return path in PUBLIC_SEED_FILES
