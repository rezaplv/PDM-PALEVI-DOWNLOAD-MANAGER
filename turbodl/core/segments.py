"""Pembagian berkas menjadi potongan byte dan pembagian ulang dinamis."""

from __future__ import annotations

import threading
from dataclasses import dataclass

#: Potongan di bawah ukuran ini tidak layak dipecah lagi; biaya koneksi baru
#: lebih besar daripada keuntungan paralelnya.
MIN_SPLIT_SIZE = 1024 * 1024  # 1 MB


@dataclass(slots=True)
class Segment:
    index: int
    start: int          # offset byte pertama (inklusif)
    end: int            # offset byte terakhir (inklusif)
    pos: int            # offset byte berikutnya yang sudah selesai ditulis
    active: bool = False
    in_flight: int = 0  # byte yang sedang ditulis ke disk oleh worker aktif

    @property
    def remaining(self) -> int:
        return max(0, self.end - self.pos + 1)

    @property
    def total(self) -> int:
        return max(0, self.end - self.start + 1)

    @property
    def downloaded(self) -> int:
        return max(0, self.pos - self.start)

    @property
    def done(self) -> bool:
        return self.pos > self.end

    def to_dict(self) -> dict:
        return {"index": self.index, "start": self.start, "end": self.end, "pos": self.pos}

    @classmethod
    def from_dict(cls, data: dict) -> "Segment":
        return cls(
            index=int(data["index"]),
            start=int(data["start"]),
            end=int(data["end"]),
            pos=int(data["pos"]),
        )


class SegmentTable:
    """Kumpulan potongan berkas beserta aturan siapa mengerjakan apa.

    Inti percepatan ada di `acquire()`: begitu satu worker selesai, ia tidak
    menganggur melainkan merebut separuh belakang dari potongan yang sisanya
    paling banyak. Jadi satu koneksi lambat tidak menahan seluruh unduhan,
    persis perilaku dynamic segmentation di IDM.
    """

    def __init__(self, segments: list[Segment], min_split: int = MIN_SPLIT_SIZE) -> None:
        self._segments = segments
        self._min_split = max(64 * 1024, int(min_split))
        self._lock = threading.Lock()
        self._next_index = (max((s.index for s in segments), default=-1)) + 1

    @classmethod
    def for_size(
        cls, size: int, connections: int, min_split: int = MIN_SPLIT_SIZE
    ) -> "SegmentTable":
        """Bagi rata `size` byte ke sejumlah potongan awal."""
        connections = max(1, int(connections))
        # Jangan buat 16 koneksi untuk berkas 200 KB.
        usable = max(1, min(connections, max(1, size // min_split)))
        base, extra = divmod(size, usable)
        segments: list[Segment] = []
        cursor = 0
        for i in range(usable):
            length = base + (1 if i < extra else 0)
            segments.append(Segment(index=i, start=cursor, end=cursor + length - 1, pos=cursor))
            cursor += length
        return cls(segments, min_split)

    @property
    def lock(self) -> threading.Lock:
        return self._lock

    def snapshot(self) -> list[Segment]:
        with self._lock:
            return [
                Segment(s.index, s.start, s.end, s.pos, s.active) for s in self._segments
            ]

    def all_segments(self) -> list[Segment]:
        """Akses mentah; pemanggil wajib memegang `lock` bila mengubah isi."""
        return self._segments

    def downloaded(self) -> int:
        with self._lock:
            return sum(s.downloaded for s in self._segments)

    def remaining(self) -> int:
        with self._lock:
            return sum(s.remaining for s in self._segments)

    def is_complete(self) -> bool:
        with self._lock:
            return all(s.done for s in self._segments)

    def advance(self, segment: Segment, nbytes: int) -> None:
        with self._lock:
            segment.pos += nbytes

    def begin_write(self, segment: Segment, max_bytes: int) -> tuple[int, int]:
        """Klaim rentang `[pos, pos + n - 1]` agar tidak dipotong `_split_busiest_locked`
        selama worker menulis ke disk tanpa global file lock."""
        with self._lock:
            avail = segment.end - segment.pos + 1
            if avail <= 0 or max_bytes <= 0:
                segment.in_flight = 0
                return segment.pos, 0
            n = min(max_bytes, avail)
            segment.in_flight = n
            return segment.pos, n

    def end_write(self, segment: Segment, nbytes: int) -> int:
        """Tandai penulisan `nbytes` selesai dan kembalikan sisa byte segmen."""
        with self._lock:
            segment.pos += nbytes
            segment.in_flight = 0
            return max(0, segment.end - segment.pos + 1)

    def abort_write(self, segment: Segment) -> None:
        with self._lock:
            segment.in_flight = 0

    def release(self, segment: Segment) -> None:
        with self._lock:
            segment.in_flight = 0
            segment.active = False

    def acquire(self) -> Segment | None:
        """Ambil pekerjaan berikutnya, atau None bila sudah tidak ada."""
        with self._lock:
            for seg in self._segments:
                if not seg.active and not seg.done:
                    seg.active = True
                    return seg
            return self._split_busiest_locked()

    def _split_busiest_locked(self) -> Segment | None:
        donor = max(
            (s for s in self._segments if s.active),
            key=lambda s: max(0, s.end - (s.pos + s.in_flight) + 1),
            default=None,
        )
        if donor is None:
            return None
        safe_pos = donor.pos + donor.in_flight
        splittable = donor.end - safe_pos + 1
        if splittable < self._min_split * 2:
            return None

        # Titik potong di tengah sisa pekerjaan di luar byte yang sedang ditulis donor.
        midpoint = safe_pos + splittable // 2
        new_seg = Segment(
            index=self._next_index,
            start=midpoint,
            end=donor.end,
            pos=midpoint,
            active=True,
        )
        self._next_index += 1
        donor.end = midpoint - 1
        self._segments.append(new_seg)
        return new_seg

    def to_list(self) -> list[dict]:
        with self._lock:
            return [s.to_dict() for s in self._segments]

    @classmethod
    def from_list(cls, data: list[dict], min_split: int = MIN_SPLIT_SIZE) -> "SegmentTable":
        segments = [Segment.from_dict(d) for d in data]
        segments.sort(key=lambda s: s.start)
        return cls(segments, min_split)
