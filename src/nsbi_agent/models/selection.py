"""UFO model queries, pinned identities and source selection."""
from typing import Annotated, Literal

from pydantic import Field, model_validator

from nsbi_agent.checkers.contracts import StrictModel

ModelID = Annotated[str, Field(min_length=1)]


class ModelQuery(StrictModel):
    model_id: ModelID | None = None
    version: str | None = None
    basis: str | None = None
    flavour_scheme: str | None = None
    ew_input_scheme: str | None = None
    collection: Literal['official', 'tutorial', 'builtin'] = 'official'

    @model_validator(mode='after')
    def reject_null_selection(self):
        """Require callers to omit unspecified selection fields, allowing explicit null for version."""
        for name in self.model_fields_set - {'version'}:
            if getattr(self, name) is None:
                raise ValueError(name + ': omit the field instead of assigning null')
        return self


FLAVOURS = ('general', 'U35', 'MFV', 'top', 'topU3l')
EW_SCHEMES = ('alphaScheme', 'MwScheme')
RELEASE = '3.0.2'
OFFICIAL_COMMIT = 'db7d4a80bdcff424eee27dde71f1eb09ac894039'


def select_identity(request: ModelQuery) -> dict:
    """Resolve a pinned model identity and reject conflicts between the model name and supplied schemes."""
    from nsbi_agent.models.catalog import CatalogError
    if request.collection == 'builtin':
        if request.model_id != 'sm' or request.version not in (None, '2.9.27'):
            raise CatalogError('UNSUPPORTED_MODEL', 'The pinned native model is MadGraph 2.9.27 sm')
        if request.basis or request.flavour_scheme or request.ew_input_scheme:
            raise CatalogError('MODEL_SELECTION_CONFLICT', 'Omit SMEFTsim basis and scheme fields for native sm')
        return {'model_id': 'sm', 'version': '2.9.27'}
    identities = {f'SMEFTsim_{flavour}_{ew}_UFO': {
        'model_id': f'SMEFTsim_{flavour}_{ew}_UFO', 'version': RELEASE,
        'basis': 'Warsaw', 'flavour_scheme': flavour, 'ew_input_scheme': ew,
    } for flavour in FLAVOURS for ew in EW_SCHEMES}
    model_id = (f'SMEFTsim_{request.flavour_scheme or "U35"}_{request.ew_input_scheme or "MwScheme"}_UFO'
                if request.model_id is None else request.model_id)
    if model_id not in identities:
        raise CatalogError('UNSUPPORTED_MODEL', 'Choose flavour_scheme from ' + str(FLAVOURS)
                           + ' and ew_input_scheme from ' + str(EW_SCHEMES))
    identity = identities[model_id]
    for field in ('basis', 'flavour_scheme', 'ew_input_scheme'):
        value = getattr(request, field)
        if value is not None and value != identity[field]:
            raise CatalogError('MODEL_SELECTION_CONFLICT', f'{field}={value}; {model_id} requires {identity[field]}')
    if request.version is not None and request.version != RELEASE:
        raise CatalogError('UNSUPPORTED_MODEL_VERSION', 'Installed release: ' + RELEASE)
    return identity


def simulation_model_query(selection: dict) -> ModelQuery:
    """Keep tutorial omission defaults; explicit model premises select official sources.

    A resolved spec retains its collection, so replay never reinterprets defaults.
    Explicit tutorial + unsupported premises is an error, never a fallback.
    """
    fields = {k: v for k, v in selection.items()
              if k in {'model_id', 'version', 'basis', 'flavour_scheme', 'ew_input_scheme', 'collection'}}
    if fields.get('model_id') == 'sm':
        fields.setdefault('collection', 'builtin')
    if 'collection' not in fields:
        explicit_identity = any(k in fields for k in ('model_id', 'basis', 'flavour_scheme', 'ew_input_scheme'))
        fields['collection'] = 'official' if explicit_identity else 'tutorial'
    return ModelQuery.model_validate(fields)
