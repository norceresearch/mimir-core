# norce-mimir-core

The Python side of [mimir-core](https://github.com/norceresearch/mimir-core),
imported as `mimir_core`: `@iceberg` reads Iceberg tables into a function's
arguments and writes what it returns back, for the classes a MIMIR types crate
generates. A catalog connection for Lakekeeper is included, and optional.

```python
from mimir_core.iceberg import Iceberg

iceberg = Iceberg(catalog=get_catalog)


@iceberg(writes=FishWeights, reads=[Fish])
def weigh(fish): ...
```

The [repository's README](https://github.com/norceresearch/mimir-core#reading-and-writing-the-tables)
has the rest.
