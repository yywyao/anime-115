import assert from 'node:assert/strict'
import test from 'node:test'
import { browseGenres } from '../catalogue-genres.js'

test('catalogue categories split union genres and remove synonyms and tags', () => {
    assert.deepEqual(browseGenres([
        { name: '动作与冒险' }, 'Action', '冒险', '科幻＆奇幻', 'Sci-Fi & Fantasy',
        '机甲', 'Mecha', '治愈', 'Netflix', { name: '动画' },
    ]), ['动作', '冒险', '奇幻', '科幻', '机战'])
})

test('unrecognized and missing labels do not add a filter', () => {
    assert.deepEqual(browseGenres(null), [])
    assert.deepEqual(browseGenres([{}, null, 'Film', '电视电影']), [])
})
