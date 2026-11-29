"""Match external subtitles within a task using its original video names."""
from collections import Counter, defaultdict
import posixpath
import re
import unicodedata

from . import releases


EXTENSIONS={'.ass','.ssa','.srt','.sub','.idx','.vtt','.sup'}
_LANGUAGE=r'(?:chs|cht|sc|tc|gb|big5|chinese|zh(?:[-_](?:hans|hant|cn|tw|hk))?|chi|zho|jpn|jap|ja|jp|eng|en|forced|sdh|简中(?:双语)?|繁中(?:双语)?|简日(?:双语)?|繁日(?:双语)?|简繁(?:日)?(?:双语)?|中日(?:双语)?|中字|日文|简体|繁体)'
_TRACK=re.compile(r'(?i)(?:[. _-](?P<dot>'+_LANGUAGE+r'(?:[&+_-]'+_LANGUAGE+r')*)|\[(?P<bracket>'+_LANGUAGE+r'(?:[&+_-]'+_LANGUAGE+r')*)\])$')
_TECHNICAL=re.compile(r'(?i)\s*\[(?:(?:tv?ver|web(?:[-_. ]?(?:dl|rip))?|bdrip|bluray|hdtv|2160p|1080p|720p|480p|4k|hevc|av[1c]|[xh]26[45]|10bit|8bit|aac|flac|mkv|mp4)[-_. +]*)+\]$')


def _key(value):
    return unicodedata.normalize('NFKC',value).casefold()


def _track(stem):
    labels=[]
    while match:=_TRACK.search(stem):
        labels.insert(0,match['dot'] or match['bracket'])
        stem=stem[:match.start()].rstrip(' ._-')
    return stem,'.'+'.'.join(labels) if labels else ''


def _release_key(stem):
    parsed=releases.parse(stem)
    if not parsed['episodes']:return None
    # Video and subtitle releases commonly put different technical and
    # language labels after the episode token.  Those labels are not part of
    # the release identity: e.g. ``[42][1080p][中日双语]`` and
    # ``[42][TVVer_1080p]`` are the same video with different track metadata.
    # Strip only known trailing labels; keep the publisher/title/episode part
    # intact so similarly numbered files cannot be cross-paired.
    while True:
        before=stem
        stem=_TECHNICAL.sub('',stem)
        stem=re.sub(r'(?i)\s*\[(?:'+_LANGUAGE+r'(?:[&+_/-]'+_LANGUAGE+r')*)\]$','',stem)
        if stem==before:break
    return _key(stem.rstrip()),parsed['resolution']


def match_subtitles(videos, files):
    """Return subtitle ID -> (video ID, track suffix) for uniquely matched siblings.

    Videos map to the current path followed by any verified original basenames
    in that same directory. Technical tags can differ, but the remaining
    publisher name must be identical and must contain an episode number.
    """
    exact=defaultdict(set)
    technical=defaultdict(set)
    for file_id,paths in videos.items():
        for path in paths:
            directory,name=posixpath.split(path)
            stem=posixpath.splitext(name)[0]
            exact[directory,_key(stem)].add(file_id)
            if key:=_release_key(stem):technical[directory,key[0]].add((file_id,key[1]))
    matches={}
    for file_id,path in files.items():
        directory,name=posixpath.split(path)
        stem,extension=posixpath.splitext(name)
        if extension.casefold() not in EXTENSIONS:continue
        base,suffix=_track(stem)
        candidates=exact[directory,_key(stem)] or exact[directory,_key(base)]
        if not candidates and (key:=_release_key(base)):
            candidates={video for video,resolution in technical[directory,key[0]]
                        if resolution==key[1] or 'unknown' in (resolution,key[1])}
        if len(candidates)==1:matches[file_id]=(next(iter(candidates)),suffix)
    return matches


def rename_targets(videos,files):
    """Use the video stem, retaining language when tracks would share an extension."""
    matches=match_subtitles({key:source for key,(source,_) in videos.items()},files)
    extensions={key:posixpath.splitext(files[key])[1].casefold() for key in matches}
    number=Counter((video,extensions[key]) for key,(video,_) in matches.items())
    result={}
    for file_id,(video,suffix) in matches.items():
        ext=extensions[file_id]
        if videos[video][1] is None:continue
        paired={'.idx','.sub'} if ext in {'.idx','.sub'} else {ext}
        preserve=any(number[video,value]>1 for value in paired)
        target=posixpath.splitext(videos[video][1])[0]
        result[file_id]=target+(suffix if preserve else '')+ext
    collisions=Counter(_key(path) for path in result.values())
    return {file_id:path for file_id,path in result.items() if collisions[_key(path)]==1}
