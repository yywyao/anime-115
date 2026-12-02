export function bangumiSubjectId(work) {
    const value = work?.provider_ids?.bangumi ?? work?.bangumi_id
    const id = value == null ? '' : String(value)
    return /^[1-9]\d*$/.test(id) ? id : undefined
}
