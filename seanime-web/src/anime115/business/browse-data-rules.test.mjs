import assert from 'node:assert/strict'
import test from 'node:test'
import { eligibleBrowseWork, featuredBrowseWorks } from '../browse-data-rules.mjs'

test('works without RSS, resources or inventory remain visible on home and discover', () => {
    const work = {
        id: 'catalog~no-resource',
        country: 'JP',
        format: 'TV',
        title: 'Ave Mujica',
        poster: '/placeholder.svg',
        ratings: {},
        popularity: {},
    }

    assert.equal(eligibleBrowseWork(work), true)
    assert.deepEqual(featuredBrowseWorks([work], [], 'tmdb', '/placeholder.svg').map(row => row.id),
        ['catalog~no-resource'])
})
