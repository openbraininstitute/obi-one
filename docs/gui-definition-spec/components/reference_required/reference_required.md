## Reference (required)

ui_element: `reference_required`

A reference to a block that the user must select. Use it where leaving the reference empty is an error and no default exists, such as the neuron set to extract in a circuit extraction. For a reference that may be left empty, use [reference](../reference/reference.md).

- Should accept as input an `object` with `string` fields `block_name` and `block_dict_name`.
- Must not accept `null`: the schema has no `null` member in its union.
- Must not have a `default`, and the field is listed under `required` in its block.
- Should have a non-validating `reference_types` array of strings, listing every reference type the field accepts. Each entry is the class name of a `BlockReference` subclass and must match the type of one of the references allowed by the field's union.

Unlike `reference`, the field is never hidden because of a missing entry in the configuration's `default_block_reference_labels`, and it does not offer a default option.

Reference schema [reference_required](reference_schemas/reference_required.json)

### Example Pydantic implementation

```py
class Initialize(Block):
    neuron_set: NON_VIRTUAL_NEURON_SETS_REFERENCE_UNION = Field(
        title="Neuron set",
        description="Set of neurons to be extracted from the parent circuit.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE_REQUIRED,
            SchemaKey.REFERENCE_TYPES: NON_VIRTUAL_NEURON_SETS_REFERENCE_TYPES,
        },
    )
```

### UI design

A dropdown of the available blocks of the referenced types, with nothing selected at first. While nothing is selected, a yellow exclamation mark is shown, and the configuration cannot be generated. There is no design image yet.
