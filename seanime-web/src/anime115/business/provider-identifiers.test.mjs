import assert from 'node:assert/strict'
import test from 'node:test'
import { bangumiSubjectId } from './provider-identifiers.mjs'

test('Bangumi links use the provider subject ID over legacy aliases', () => {
    assert.equal(bangumiSubjectId({ bangumiId: '4092', provider_ids: { bangumi: '634708' } }), '634708')
})

test('Bangumi links accept only a positive canonical provider ID or explicit subject ID', () => {
    assert.equal(bangumiSubjectId({ provider_ids: { bangumi: 634708 } }), '634708')
    assert.equal(bangumiSubjectId({ bangumi_id: '634708' }), '634708')
    assert.equal(bangumiSubjectId({ bangumiId: '634708' }), undefined)
    assert.equal(bangumiSubjectId({ provider_ids: { bangumi: '0' }, bangumi_id: 'bad' }), undefined)
})
