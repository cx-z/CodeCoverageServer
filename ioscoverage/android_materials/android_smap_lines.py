"""Compact immutable SMAP interval lookup, without expanding generated line ranges."""

from bisect import bisect_right


class SmapLines:
    """Parser-owned construction followed by read-only logarithmic line resolution."""

    def __init__(self):
        self._pending = []
        self._ranges = None

    def add(self,output,start,count,step,file_id):
        if self._ranges is not None:
            raise ValueError('SMAP map is immutable')
        self._pending.append((output,output+count*step,start,step,file_id))

    def finish(self):
        ranges = sorted(set(self._pending))
        previous_end = 0
        for entry in ranges:
            if entry[0] < previous_end:
                raise ValueError('ambiguous overlapping SMAP output ranges')
            previous_end = entry[1]
        self._ranges = tuple(ranges)
        self._starts = tuple(entry[0] for entry in ranges)
        self._pending = None
        return self

    def __contains__(self,line):
        index = bisect_right(self._starts,line)-1
        return index >= 0 and line < self._ranges[index][1]

    def __getitem__(self,line):
        index = bisect_right(self._starts,line)-1
        if index < 0 or line >= self._ranges[index][1]:
            raise KeyError(line)
        output,end,start,step,file_id = self._ranges[index]
        return file_id,start+(line-output)//step

    def __len__(self):
        return sum(end-output for output,end,*_ in self._ranges)

    def uses_only_line(self,file_id,line):
        return all(start == line and (end-output)//step == 1 for output,end,start,step,owner in self._ranges if owner == file_id)
