const eligibleFormats = new Set(['TV', 'TV_SHORT', 'OVA', 'ONA', 'MOVIE'])

export function browsePopularity(work, source) {
    const value = work?.popularity?.[source]
    return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : 0
}

export function eligibleBrowseWork(work, selection) {
    return Boolean(selection) || (work?.country === 'JP' && eligibleFormats.has(work?.format || ''))
}

export function compareBrowseFavourites(a, b, provider) {
    return browsePopularity(b, provider) - browsePopularity(a, provider)
        || Number(b?.status === 'RELEASING') - Number(a?.status === 'RELEASING')
        || (b?.ratings?.bangumi ?? 0) - (a?.ratings?.bangumi ?? 0)
}

function hasCompleteArt(work, placeholder) {
    return Boolean((work?.posterState?.verified || (work?.poster && work.poster !== placeholder))
        && work?.backdrop && work?.overview && work?.chineseTitle)
}

export function featuredBrowseWorks(seasonal, extra, provider, placeholder) {
    const favourites = (a, b) => compareBrowseFavourites(a, b, provider)
    const complete = seasonal.filter(work => hasCompleteArt(work, placeholder)).sort(favourites)
    const withBackdrop = seasonal.filter(work => work?.backdrop && work?.poster
        && work.poster !== placeholder && work?.chineseTitle).sort(favourites)
    const withMetadata = seasonal.filter(work => work?.chineseTitle && work?.overview).sort(favourites)
    const lead = withBackdrop.length ? withBackdrop : withMetadata.length ? withMetadata : [...seasonal].sort(favourites)
    return [...new Map([...complete, ...extra, ...lead].map(work => [work.id, work])).values()].slice(0, 12)
}
