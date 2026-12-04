## block_union

ui_element: `block_union`

- They should contain a single `oneOf` array with block schemas.

Reference schema: [block_union](reference_schemas/block_union.jsonc)

### Example Pydantic implementation

```py
class Config:

    ## SimulationNeuronSetUnion is a union of blocks (i.e. classes with block_elements)

    neuron_set: SimulationNeuronSetUnion = Field(
        title="Neuron set",
        description="Neuron set for the simulation.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_UNION,
            SchemaKey.GROUP: "Group 1", # Must be present in its parent's config `group_order` array,
            SchemaKey.GROUP_ORDER: 0, # Unique within the group.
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

<img src="designs/block_union.png"  width="500" />
