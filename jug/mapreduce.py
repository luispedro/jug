# Copyright (C) 2008-2026, Luis Pedro Coelho <luis@luispedro.org>
# vim: set ts=4 sts=4 sw=4 expandtab smartindent:
# License : MIT

'''
mapreduce: Build tasks that follow a map-reduce pattern.
'''


from .task import Task, TaskletMixin
from .utils import identity
from .hash import hash_one

from itertools import chain

__all__ = [
    'mapreduce',
    'map',
    'currymap',
    'reduce',
    ]

def _get_function(f):
    if getattr(f, '_jug_is_task_generator', False):
        hvalue = hash_one(f)
        f = f.f
        f.__jug_hash__ = lambda: hvalue
        return f
    return f

def _jug_map_reduce(reducer, mapper, inputs):
    from functools import reduce
    reducer = _get_function(reducer)
    mapper = _get_function(mapper)
    return reduce(reducer, _jug_map(mapper, inputs))

def _jug_reduce(reducer, inputs):
    from functools import reduce
    reducer = _get_function(reducer)
    return reduce(reducer, chain(inputs))

def _check_step(name, step, minimum):
    # Smaller steps never end: _break_up would not advance, or each round of
    # reduce tasks would be as long as the previous one
    if step < minimum:
        raise ValueError(f'jug.mapreduce: {name} must be at least {minimum} (got {step!r})')


def _break_up(lst, step):
    start = 0
    next = step
    while start < len(lst):
        yield lst[start:next]
        start = next
        next += step


def _jug_map(mapper, es):
    if mapper is None:
        mapper = lambda x: x
    return [mapper(e) for e in es]

def _jug_map_curry(mapper, es):
    return [mapper(*e) for e in es]


def mapreduce(reducer, mapper, inputs, map_step=4, reduce_step=8):
    '''
    task = mapreduce(reducer, mapper, inputs, map_step=4, reduce_step=8)

    Create a task that does roughly the following::

        reduce(reducer, map(mapper, inputs))

    Roughly because the grouping of operations might be different (the order
    of the inputs is preserved). In particular, `reducer` should be
    associative (it does not need to be commutative).

    If ``inputs`` is empty, the result is ``identity([])``.

    Parameters
    ----------
    reducer : associative function
            This should map
                  Y_0,Y_1 -> Y'
    mapper : function from X -> Y
    inputs : list of X

    map_step : integer, optional
            Number of mapping operations to do in one go.
            This is what defines an inner task. (default: 4)
    reduce_step : integer, optional
            Number of inputs to reduce in one go, at least 2.
            (default: 8)

    Returns
    -------
    task : jug.Task object
    '''
    _check_step('map_step', map_step, 1)
    _check_step('reduce_step', reduce_step, 2)
    reducers = [Task(_jug_map_reduce, reducer, mapper, input_i) for input_i in _break_up(inputs, map_step)]
    while len(reducers) > 1:
        reducers = [Task(_jug_reduce, reducer, reduce_i) for reduce_i in _break_up(reducers, reduce_step)]
    if len(reducers) == 0:
        return identity([])
    elif len(reducers) == 1:
        return reducers[0]
    else:
        assert False, 'This is a bug'

class block_access_slice(TaskletMixin):
    '''
    A slice of a ``block_access`` object (see ``map``)
    '''
    __slots__ = ('base', 'start', 'stop', 'stride', '_hvalue')
    def __init__(self, access, orig):
        self.base = access
        self.start,self.stop,self.stride = orig
        self._hvalue = None

    def _range(self):
        return range(self.start, self.stop, self.stride)

    def __getitem__(self, p):
        if isinstance(p, slice):
            r = self._range()[p]
            return block_access_slice(self.base, (r.start, r.stop, r.step))
        elif isinstance(p, int):
            return self.base[self._range()[p]]
        else:
            raise TypeError

    def __len__(self):
        return len(self._range())

    def __jug_hash__(self):
        if self._hvalue is not None:
            return self._hvalue
        self._hvalue = hash_one({
            'type': 'map-access-slice',
            'base': self.base,
            'start': self.start,
            'stop': self.stop,
            'stride': self.stride,
        })
        return self._hvalue

    def __jug_dependencies__(self):
        blocks = sorted(set(i // self.base.block_size for i in self._range()))
        return [self.base.blocks[b] for b in blocks]

    def __jug_value__(self):
        from .task import value
        return [value(self[i]) for i in range(len(self))]

    def can_load(self):
        return self.base.can_load()


class block_access(TaskletMixin):
    '''
    List-like view over the results of the tasks created by ``map``

    Each of the ``blocks`` (tasks) returns a list of up to ``block_size``
    elements. Indexing returns the corresponding element (as a Tasklet) and
    slicing returns a ``block_access_slice``.
    '''
    __slots__ = ('blocks','block_size', 'len','_hvalue')
    def __init__(self, blocks, block_size, len):
        self.blocks = blocks
        self.block_size = block_size
        self.len = len
        self._hvalue = None

    def __getitem__(self, p):
        if isinstance(p, slice):
            return block_access_slice(self, p.indices(self.len))
        elif isinstance(p, int):
            if p < 0:
                p += self.len
            if not (0 <= p < self.len):
                raise IndexError
            b = p//self.block_size
            bi = p % self.block_size
            return self.blocks[b][bi]
        else:
            raise TypeError

    def __len__(self):
        return self.len

    def __jug_hash__(self):
        if self._hvalue is not None:
            return self._hvalue
        value = hash_one({
            'type': 'map-access',
            'len': self.len,
            'blocks': self.blocks,
            'block_size': self.block_size,
        })
        self._hvalue = value
        return value


    def __jug_dependencies__(self):
        return self.blocks

    def __jug_value__(self):
        from .task import value
        res = []
        for blk in self.blocks:
            res.extend(value(blk))
        return res

    def can_load(self):
        return all(b.can_load() for b in self.blocks)

def map(mapper, sequence, map_step=4):
    '''
    sequence' = map(mapper, sequence, map_step=4)

    Roughly equivalent to::

        sequence' = [Task(mapper,s) for s in sequence]

    except that the tasks are grouped in groups of `map_step`

    Parameters
    ----------
    mapper : function
        function from A -> B
    sequence : list of A
    map_step : integer, optional
        nr of elements to process per task. This should be set so that each
        task takes the right amount of time.

    Returns
    -------
    sequence' : sequence of B
        sequence'[i] = mapper(sequence[i]). If ``map_step == 1``, this is a
        list of tasks. Otherwise, it is a list-like object (supporting
        ``len()``, indexing and slicing), which can be passed to other tasks.

    See Also
    --------
    mapreduce
    currymap: function
        Curried version of this function
    '''
    _check_step('map_step', map_step, 1)
    if map_step == 1:
        mapper = _get_function(mapper)
        return [Task(mapper, s) for s in sequence]
    blocks = []
    n = 0
    for ss in _break_up(sequence, map_step):
        blocks.append(
            Task(_jug_map, _get_function(mapper), ss)
            )
        n += len(ss)
    return block_access(blocks, map_step, n)

def currymap(mapper, sequence, map_step=4):
    '''
    sequence' = currymap(mapper, sequence, map_step=4)

    Roughly equivalent to::

        sequence' = [Task(mapper,*s) for s in sequence]

    except that the tasks are grouped in groups of `map_step`

    Parameters
    ----------
    mapper : function
        function from A1 -> A2 ... -> An -> B
    sequence : list of (A1,A2,...,An)
    map_step : integer, optional
        nr of elements to process per task. This should be set so that each
        task takes the right amount of time.

    Returns
    -------
    sequence' : list of B
        sequence'[i] = mapper(*sequence[i])

    See Also
    --------
    mapreduce: function
    map: function
        Uncurried version of this function
    '''
    _check_step('map_step', map_step, 1)
    if map_step == 1:
        mapper = _get_function(mapper)
        return [Task(mapper, *s) for s in sequence]
    result = []
    for ss in _break_up(sequence, map_step):
        t = Task(_jug_map_curry, _get_function(mapper), ss)
        for i,_ in enumerate(ss):
            result.append(t[i])
    return result




def reduce(reducer, inputs, reduce_step=8):
    '''
    task = reduce(reducer, inputs, reduce_step=8)

    Create a task that does roughly the following::

        functools.reduce(reducer, inputs)

    Roughly because the grouping of operations might be different (the order
    of the inputs is preserved). In particular, `reducer` should be
    associative (it does not need to be commutative).

    If ``inputs`` is empty, the result is ``identity([])``.

    Parameters
    ----------
    reducer : associative function
            This should map
                  Y_0,Y_1 -> Y'
    inputs : list of Y
        Tasks or values
    reduce_step : integer, optional
            Number of inputs to reduce in one go, at least 2.
            (default: 8)

    Returns
    -------
    task : jug.Task object

    See Also
    --------
    mapreduce
    '''
    return mapreduce(reducer, None, inputs, reduce_step=reduce_step)

