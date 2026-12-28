"""Write-once local evidence. A receipt points to an already durable, immutable body."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from research.prospective import immutable_json
from . import PLAN, PLAN_HASH, check, checksum, digest, strict_load, timestamp, utc
from .study import Study

CLOSE = timestamp(PLAN['closeAt'])
GENESIS = dict(protocol=PLAN['protocol'],planSha256=PLAN_HASH,model=PLAN['model'],
               market=PLAN['market'],calibrationSha256=PLAN['chartsModelSha256'])


def clock():
    return datetime.now(timezone.utc)


@contextmanager
def locked(directory,write):
    fd = os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield fd
    finally:
        os.close(fd)


def publish(path,value):
    """Never overwrite an existing file or leave a partially written receipt."""
    with TemporaryDirectory(dir=path.parent.parent) as stage:
        tmp = Path(stage)/'evidence.json'
        immutable_json(tmp,value)
        tmp.chmod(0o400)
        with tmp.open('rb') as src:
            os.fsync(src.fileno())
        os.link(tmp,path)
        fd = os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def load(path):
    check(path.is_file() and not path.is_symlink(),'missing_evidence')
    return strict_load(path.read_bytes())


def seal(root,study,event):
    seq = study.seq+1
    key = digest(event)
    path = root/'bodies'/(key+'.json')
    if path.exists():
        check(digest(load(path))==key,'body_mismatch')
    else:
        publish(path,event)
    # A slow calculation or disk can cross the eligibility boundary. The body
    # is already on disk before observing the decisive timestamp.
    at = clock()
    check(at>=timestamp(event['preparedAt']),'clock_reversed')
    check(at<CLOSE,'study_closed')
    entry = dict(seq=seq,previous=study.head,bodySha256=key,registeredAt=utc(at))
    head = digest(entry)
    study.apply(event,at,head)
    publish(root/'receipts'/f'{seq:08d}.json',dict(entry=entry,head=head))
    return study


def initialize(directory):
    root = Path(directory)
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    with locked(root,True) as fd:
        check(not any(root.iterdir()),'store_not_empty')
        now = clock()
        check(now<CLOSE,'study_closed')
        for name in ('bodies','receipts'):
            (root/name).mkdir(mode=0o700)
        os.fsync(fd)
        return seal(root,Study(),dict(kind='init',preparedAt=utc(now),nonce=uuid4().hex,**GENESIS))


def rerun(study,event,archive):
    """Optional independent replay from original local files, always read-only."""
    def original(key):
        check(key in archive,'missing_original')
        raw = archive[key].read_bytes()
        check(checksum(raw)==key,'original_mismatch')
        return raw
    return study.prepare(event['league'],event['season'],timestamp(event['observedAt']),
                         original(event['calendarSha256']),[original(s) for s in event['historySha256s']],
                         timestamp(event['preparedAt']),
                         original(event['metadataSha256']) if event.get('metadataSha256') else None)


def restore(root,archive=None):
    study = Study()
    used = set()
    for name in ('receipts','bodies'):
        check((root/name).is_dir() and not (root/name).is_symlink(),'invalid_store')
    paths = sorted((root/'receipts').iterdir())
    check(paths,'missing_genesis')
    for seq,path in enumerate(paths):
        check(path.name==f'{seq:08d}.json','receipt_sequence')
        receipt = load(path)
        entry,head = receipt['entry'],receipt['head']
        check(digest(entry)==head and entry['seq']==seq and entry['previous']==study.head,
              'broken_receipt_chain')
        key = entry['bodySha256']
        check(isinstance(key,str) and len(key)==64 and all(c in '0123456789abcdef' for c in key),
              'invalid_digest')
        event = load(root/'bodies'/(key+'.json'))
        check(digest(event)==key,'body_mismatch')
        used.add(key+'.json')
        registered = timestamp(entry['registeredAt'])
        prepared = timestamp(event['preparedAt'])
        check(prepared<=registered<CLOSE and (not seq or study.at<=prepared),'invalid_receipt_time')
        if not seq:
            check(event['kind']=='init' and all(event[k]==v for k,v in GENESIS.items()),'wrong_protocol')
        elif archive is not None and event['kind']=='calendar':
            check(digest(rerun(study,event,archive))==key,'source_replay_mismatch')
        study.apply(event,registered,head)
    study.orphan_count = len({p.name for p in (root/'bodies').iterdir()}-used)
    study.replayed = archive is not None
    return study


def access(directory,*,expect_head=None,change=None,archive=None):
    root = Path(directory)
    with locked(root,change is not None):
        study = restore(root,archive)
        if expect_head is not None:
            check(study.head==expect_head,'unexpected_head')
        now = clock()
        check(now>=study.at,'clock_reversed')
        if change is not None:
            check(now<CLOSE,'study_closed')
            event = change(study,now)
            return seal(root,study,event)
        study.as_of = now
        return study
