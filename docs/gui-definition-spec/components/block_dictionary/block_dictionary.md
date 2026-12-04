## block_dictionary

ui_element: `block_dictionary`

- They should contain no `properties`
- They should contain `additionalProperties` with a single `oneOf` array with block schemas.
- They should contain a `singular_name`.
- They may contain an `add_new_title` (`SchemaKey.ADD_NEW_TITLE`): the heading over the block types offered when an entry is added. Without it the UI shows "Add new <singular_name>...". An `add_new_description` (`SchemaKey.ADD_NEW_DESCRIPTION`), in markdown, is shown under that heading. Neuron set dictionaries use "New Neuron Set..." with a description of the population types and ways of selecting.
- They should contain a `reference_types` array of strings, listing every `BlockReference` subclass that this dictionary **provides** — i.e. the reference types whose `block` resolves to an entry in this dictionary. A dictionary that provides only one reference type still uses a single-element list.

Reference schema: [block_dictionary](reference_schemas/block_dictionary.jsonc)

### Example Pydantic implementation

A dictionary that provides a single reference type:

```py
class Config:

    ## SimulationNeuronSetUnion is a union of blocks (i.e. classes with block_elements)

    neuron_sets: dict[str, SimulationNeuronSetUnion] = Field(
        default_factory=dict,
        title="Neuron sets",
        description="Neuron sets for the simulation.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.GROUP: "Group 1", # Must exit in parent config's `group_order` array
            SchemaKey.GROUP_ORDER: 0, # Unique within the group
            SchemaKey.SINGULAR_NAME: "Neuron Set",
            SchemaKey.REFERENCE_TYPES: [NeuronSetReference.__name__],
        }
    )

```

A dictionary that provides multiple reference types — one per block class in the union (see `CircuitSimulationScanConfig.neuron_sets` for an example using the pre-defined `ALL_NEURON_SETS_REFERENCE_TYPES` constant from `unions_and_references/combined_neuron_sets.py`):

```py
class Config:

    neuron_sets: dict[str, AtomicAllNeuronSetUnion] = Field(
        default_factory=dict,
        title="Neuron sets",
        description="Neuron sets for the simulation.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.GROUP: BlockGroup.CIRCUIT_COMPONENTS_BLOCK_GROUP,
            SchemaKey.GROUP_ORDER: 1,
            SchemaKey.SINGULAR_NAME: "Neuron Set",
            SchemaKey.REFERENCE_TYPES: [
                BiophysicalNeuronSetReference.__name__,
                VirtualNeuronSetReference.__name__,
                PointNeuronSetReference.__name__,
            ],
        }
    )

```

### Grouping the block types

A block class may set `block_type_group` (`SchemaKey.BLOCK_TYPE_GROUP`) in its `json_schema_extra_additions`: a heading the UI lists it under when it offers the block types to choose from. Groups appear in the order their first block type appears in `oneOf`, and block types without one are listed last, under "Other" when the others are grouped. Stimuli are grouped by `StimulusGroup` (current clamps that are absolute, a percentage of threshold current or the holding current; conductance clamps that are absolute or a percentage of input conductance; and spike replay), with the stimulus unions ordered so the groups come in that order. Neuron sets are grouped by their population type, set in `NeuronSet.__init_subclass__` from `_neuron_set_population_type`.

```py
class MyStimulus(Block):
    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.BLOCK_TYPE_GROUP: "Current injections",
    }
```

### UI design

<img src="designs/block_dictionary.png"  width="300" />
