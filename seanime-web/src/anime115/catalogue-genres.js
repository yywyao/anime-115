export const standardGenres = [
    '动作', '冒险', '喜剧', '剧情', '奇幻', '科幻', '悬疑', '恐怖', '爱情',
    '日常', '校园', '运动', '音乐', '机战', '魔法少女', '心理', '超自然', '惊悚', '轻情色',
]

const aliases = new Map([
    ...standardGenres.map(name => [name, [name]]),
    ['supernatural', ['超自然']], ['thriller', ['惊悚']], ['ecchi', ['轻情色']],
    ['action', ['动作']], ['adventure', ['冒险']], ['comedy', ['喜剧']], ['drama', ['剧情']],
    ['fantasy', ['奇幻']], ['science fiction', ['科幻']], ['sci-fi', ['科幻']],
    ['mystery', ['悬疑']], ['horror', ['恐怖']], ['romance', ['爱情']],
    ['slice of life', ['日常']], ['school', ['校园']], ['sports', ['运动']],
    ['music', ['音乐']], ['mecha', ['机战']], ['mahou shoujo', ['魔法少女']],
    ['magical girl', ['魔法少女']], ['psychological', ['心理']],
    ['爱情片', ['爱情']], ['悬疑片', ['悬疑']], ['音乐片', ['音乐']], ['剧情片', ['剧情']],
    ['机甲', ['机战']], ['戀愛', ['爱情']], ['恋爱', ['爱情']],
    ['动作冒险', ['动作', '冒险']], ['动作与冒险', ['动作', '冒险']], ['動作與冒險', ['动作', '冒险']],
    ['action & adventure', ['动作', '冒险']],
    ['科幻&奇幻', ['科幻', '奇幻']], ['科幻与奇幻', ['科幻', '奇幻']], ['科幻與奇幻', ['科幻', '奇幻']],
    ['sci-fi & fantasy', ['科幻', '奇幻']], ['science fiction & fantasy', ['科幻', '奇幻']],
])

export function browseGenres(values = []) {
    const found = new Set()
    for (const value of values || []) {
        const name = typeof value === 'string' ? value : value?.name
        if (typeof name !== 'string') continue
        const key = name.normalize('NFKC').trim().toLowerCase().replace(/\s+/g, ' ')
        for (const genre of aliases.get(key) || []) found.add(genre)
    }
    return standardGenres.filter(genre => found.has(genre))
}

export const genreLabel = name => browseGenres([name]).join('、') || name
