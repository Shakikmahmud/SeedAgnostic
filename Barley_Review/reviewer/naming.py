from __future__ import annotations

from dataclasses import dataclass,replace
from datetime import time
from pathlib import PurePosixPath
import re


STATES = ('not_germinated','in_progress','germinated')
STATE_NAMES = {'germinated':'Germinated','in_progress':'In progress','not_germinated':'Not germinated'}
SEED = re.compile(r'(?P<tray>\d{1,6})_(?P<row>[1-9]\d*)x(?P<column>[1-9]\d*)_Day(?P<day>[1-9]\d*)_(?P<clock>\d{6})\.(?:png|jpg|jpeg)$',re.I)
FRAME = re.compile(r'(?P<tray>\d{1,6})_Day(?P<day>[1-9]\d*)_(?P<clock>\d{6})(?:_(?P<preview>overlay|contact_sheet))?\.(?:png|jpg|jpeg)$',re.I)
KINDS = {'rgb':'rgb','masks':'mask','mask':'mask','crops':'crop','full_trays':'full_tray','rectified':'rectified','previews':'preview'}


def clean_relative(value: str) -> str:
    value=str(value).replace('\\','/')
    path=PurePosixPath(value)
    if path.is_absolute() or not path.parts or '..' in path.parts or re.match(r'^[A-Za-z]:',value) or '\x00' in value:
        raise ValueError('The import contains an unsafe relative path.')
    return path.as_posix()


def clock_seconds(clock: str) -> int:
    if not re.fullmatch(r'[0-9]{6}',str(clock)):raise ValueError('Filename time must contain six HHMMSS digits.')
    t=time(int(clock[:2]),int(clock[2:4]),int(clock[4:]))
    return t.hour*3600+t.minute*60+t.second


def normalize_clock(value: str) -> str:
    text=str(value).strip().replace('.',':')
    if re.fullmatch(r'[0-9]{2}:[0-9]{2}(?::[0-9]{2})?',text):
        text=text.replace(':','').ljust(6,'0')
    clock_seconds(text)
    return text


def axis_seconds(day: int,clock: str) -> int:
    if not 1<=int(day)<=10000:raise ValueError('Experiment day must be 1–10000.')
    return (int(day)-1)*86400+clock_seconds(clock)


def clock_label(clock: str) -> str:
    return f'{clock[:2]}:{clock[2:4]}:{clock[4:]}'


@dataclass(frozen=True)
class AssetKey:
    tray: str
    row: int
    column: int
    day: int
    clock: str
    kind: str

    @property
    def seconds(self):return axis_seconds(self.day,self.clock)

    @property
    def filename(self):
        seed=f'_{self.row}x{self.column}' if self.row else ''
        extra=f'_{self.kind}' if self.kind in {'overlay','contact_sheet'} else ''
        return f'{self.tray}{seed}_Day{self.day}_{self.clock}{extra}.png'

    @property
    def folder(self):
        return {'mask':'masks','crop':'crops','full_tray':'full_trays','overlay':'previews','contact_sheet':'previews'}.get(self.kind,self.kind)

    def with_kind(self,kind):return replace(self,kind=kind)


def parse_asset(value: str) -> AssetKey | None:
    path=PurePosixPath(clean_relative(value));kind=None
    for parent in reversed(path.parts[:-1]):
        if parent.lower() in KINDS:kind=KINDS[parent.lower()];break
    match=SEED.fullmatch(path.name)
    if match:
        d=match.groupdict()
        if kind not in {'rgb','mask','crop',None}:raise ValueError('A seed image is in a whole-tray directory.')
        key=AssetKey(d['tray'],int(d['row']),int(d['column']),int(d['day']),d['clock'],kind or 'unknown')
    else:
        match=FRAME.fullmatch(path.name)
        if not match:return None
        d=match.groupdict()
        frame_kind=d.get('preview') or kind
        if frame_kind not in {'full_tray','rectified','overlay','contact_sheet'}:return None
        key=AssetKey(d['tray'],0,0,int(d['day']),d['clock'],frame_kind)
    _=key.seconds
    return key
