class RenderedMetadataError(ValueError):
    def __init__(self, field, *, missing=False):
        self.field = field
        description = 'is missing' if missing else 'differs at'
        super().__init__(f'Rendered metadata {description} {field}')


def _contains(expected, actual, field):
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            raise RenderedMetadataError(field)
        for key, value in expected.items():
            if key not in actual:
                raise RenderedMetadataError(f'{field}.{key}', missing=True)
            _contains(value, actual[key], field + '.' + key)
    elif isinstance(expected, list):
        if not isinstance(actual, list) or len(expected) != len(actual):
            raise RenderedMetadataError(field)
        for index, (left, right) in enumerate(zip(expected, actual)):
            _contains(left, right, f'{field}[{index}]')
    elif (expected != actual or
          (isinstance(expected, bool) != isinstance(actual, bool))):
        raise RenderedMetadataError(field)
