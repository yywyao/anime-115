import assert from 'node:assert/strict'
import test from 'node:test'
import { artworkCandidates, artworkPlaceholder } from '../artwork-candidates.js'

test('ordered candidates survive empty reviewed fields and placeholder projections', () => {
  const candidates = artworkCandidates(['/api/artwork/first', 'https://images.example/second'], '', artworkPlaceholder,
    '/api/artwork/first', 'https://images.example/legacy', '//invalid.example/image', 'javascript:alert(1)')
  assert.deepEqual(candidates, ['/api/artwork/first', 'https://images.example/second', 'https://images.example/legacy'])
  assert.equal(candidates.find(url => !new Set(['/api/artwork/first']).has(url)), 'https://images.example/second')
})
