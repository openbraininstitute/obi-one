# Specification for JSONSchema GUI definition


## Naming Convention

All schema keys and UI element identifiers use **lowercase with underscores** (e.g. `ui_element`, `block_single`, `string_input`).

In obi-one, the [`SchemaKey` and `UIElement` enums](../../obi_one/core/schema.py) provide constants for referencing these strings in Python code. For example:

```py
from obi_one.core.schema import SchemaKey, UIElement

json_schema_extra={
    SchemaKey.UI_ELEMENT: UIElement.STRING_INPUT,  # produces "ui_element": "string_input"
}
```

These enums should be used in obi-one rather than raw strings to avoid typos.



## ScanConfigs

ScanConfigs intended for the UI require the `ui_enabled` (boolean) property. Setting this to `true` triggers the validation in continuous integration; only configs complying with the specification can be integrated into the UI. The ScanConfig is considered valid if its schema is valid and the schemas of all its elements are valid.

The schema can be tested locally with the command:
`make test-schema`


## UI Elements
ScanConfigs are composed of multiple UI elements, each corresponding to a single variable in the Python definition of the ScanConfig. For example, there is a UI element for specifying a user-defined string:
```py
file_name: str = Field(min_length=1,
                        title="File name",
                        description="description",
                        json_schema_extra={
                            "SchemaKey.UI_ELEMENT": UIElement.STRING_INPUT,
                        })
```

The `ui_element` specified in the `json_schema_extra` dictionary of the Field definition identifies the UI element which should be displayed in the user inteface for the user to enter a value of this parameter. 

Each `ui_element` identifier corresponds to a strict reference schema. Schema validation checks that the definition of the parameter fits with what is expected and required for a `string_input`. Consequently, if two elements require different schema structures, they must use unique `ui_element` identifiers, even if they are functionally similar.

All ui_elements must contain a `title` and a `description`.

### Titles

The frontend shows titles exactly as written, with no case transform. This covers field titles, root element titles, the `title` ClassVar of a block offered by a `block_union` or `block_dictionary`, and group names.

- Write titles in sentence case: capitalize the first letter and write the rest in lowercase. Proper nouns and named models keep their capitals (Hodgkin-Huxley, Tsodyks-Markram, Ornstein-Uhlenbeck, Poisson, Neuropixels, Utah), and so do acronyms and symbols, written as the field uses them (ID, RRP, EM, ACh, Mg2+, U_SE, ME-model, NEURON). A variable is written as math, even a single letter ("$m$ exponent in channel equation"). Parentheses follow the same rule: "Soma voltage recording (full experiment)", "Neuron set (target)".
- Give every field shown in the UI an explicit `title=`. Pydantic's default title is the field name in Title Case ("Random Seed").
- Keep units out of the title. Set `units` in `json_schema_extra` (`SchemaKey.UNITS: Units.CELSIUS`) and the frontend shows it next to the title: "Temperature", not "Temperature (in °C)".
- A title may contain inline math between single dollars, rendered with KaTeX, e.g. `title=r"$m_\infty$ equation"`. This includes the option titles in `title_by_key`, e.g. `r"Sigmoid equation for $\tau_m$"`. Use math rather than Unicode look-alikes: Unicode has no subscript ∞. Group names are shown in capitals, so they must not contain math.

`tests/ui_schema/test_titles.py` checks the mechanical part of these rules: no title written in capitals, no field titled with pydantic's default, no unit in parentheses, and closed `$` pairs.


## Types of UI element
There are two major types of such UI elements:

1. `Root UI elements` appear in the left hand column of the configuration interface. 
    
    - There are currently five supported types:

        - [block_single](components/block_single/block_single.md)

        - [block_info](components/block_info/block_info.md)

        - [block_union](components/block_union/block_union.md)

        - [block_dictionary](components/block_dictionary/block_dictionary.md)

        - [emodel_optimisation_parameters](components/emodel_optimisation_parameters/emodel_optimisation_parameters.md)
        
    - Root elements must have the following properties:
        - `title`
        - `description`
        - A dictionary called `json_schema_extra` (the standard name for adding extra information to the schema in Pydantic). Within the `json_schema_extra` dictionary, the following properties must be specified:
            - `group` string that points to a string in its parent config's `group_order` array.
            - `group_order` integer (unique within the group) which determines the order in which the root element appears within its specified `group`.

    - A root element can instead be marked as hidden by setting `ui_hidden = true` in its `json_schema_extra`. A hidden root element is not rendered in the UI, so it is exempt from the requirements above (`ui_element`, `group`, `group_order`, `title`, and `description` are not required). Because it is never shown or edited, a hidden root element must have a `default`. See [ui_hidden](components/ui_hidden/ui_hidden.md).

    - These properties are added to the root element in the Field definition of the parameter, with the `ui_element` string specifying the type, e.g.:
        ```py
        info: Info = Field(
            title="Example title",
            description="Example description",
            json_schema_extra={
                "SchemaKey.UI_ELEMENT": UIElement.BLOCK_SINGLE,
                "SchemaKey.GROUP": "Group 1", # Must be present in its parent's config `group_order` array,
                "SchemaKey.GROUP_ORDER": 0 # Unique within the group.
            }
        )
        ```
        
2. `Block UI elements` are properties of blocks. The parents of block elements must be blocks, never scan configs.

    - Currently supported block element types:

        - [string_input](components/string/string_input.md)

        - [string_list_input](components/string/string_input.md#string-list-input)

        - [string_list_optional](components/string/string_input.md#string-list-optional)

        - [string_selection](components/string/string_selection.md) and [string_selection_enhanced](components/string/string_selection.md#string-selection-enhanced)

        - [axon_modifier](components/axon_modifier/axon_modifier.md) (one-off)

        - [distance_function_input](components/distance_function_input/distance_function_input.md)

        - [distance_function_input_nullable](components/distance_function_input_nullable/distance_function_input_nullable.md)

        - [distribution_parameter_list](components/distribution_parameter_list/distribution_parameter_list.md)

        - [object](components/object/object.md)

        - [stochasticity](components/stochasticity/stochasticity.md) (one-off)

        - [ion_channel_model_properties](components/ion_channel_model_properties/ion_channel_model_properties.md) (one-off)

        - [string_constant](components/string/string_constant.md) and [string_constant_enhanced](components/string/string_constant.md#string-constant-enhanced)

        - [boolean_input](components/boolean_input/boolean_input.md)

        - [model_identifier](components/model_identifier/model_identifier.md)

        - [model_selector_single](components/model_selector/model_selector.md)

        - [model_identifier_multiple](components/multiple_entities/multiple_entities.md)

        - [model_identifier_grouped](components/model_identifier_grouped/model_identifier_grouped.md)

        - [task_result_selector](components/task_result_selector/task_result_selector.md)

        - [numeric](components/numeric/numeric.md)

        - [reference](components/reference/reference.md)

        - [entity_property_dropdown](components/entity_property_dropdown/entity_property_dropdown.md)

        - [neuron_property_filter](components/neuron_property_filter/neuron_property_filter.md)

        - [neuron_set_combination](components/neuron_set_combination/neuron_set_combination.md)

        - [morphology_section_type_selection](components/morphology_section_type_selection/morphology_section_type_selection.md)

        - [per_neuron_morphology_location_selection](components/per_neuron_morphology_location_selection/per_neuron_morphology_location_selection.md)

        - [variable_modification](components/neuronal_modification/BySectionListMechanismVariableNeuronalManipulation.md)

    - Legacy block elements:

        - [neuron_ids](components/neuron_ids/neuron_ids.md)

    - Blocks elements must have the following properties:
        - `ui_element`
        - `title`
        - `description`

    - Block elements can also optionally specify:
        - `unit`

    - As for root UI elements these properties are specified in the Field definition of the variable, along with the string `ui_element` specifying the type:
        ```py
        field: str = Field(min_length=1,
                            title="title",
                            description="description", 
                            json_schema_extra={
                                SchemaKey.UI_ELEMENT: UIElement.STRING_INPUT,
                            })
        ```

    
## ScanConfigs (additional)

Scan configs should additionally have the following property:

- `group_order` property which must be an array of strings determining the order in which groups of root elements appear in the UI. All values in `group_order` must be present in at least one root element's `group` string.

And the following optional property:

- `default_block_element_labels` specifying the labels for null references used in the config. If a `reference` used in the config isn't in this dictionary it will be hidden from the UI.

- ScanConfigs can optionally have the following specifed:
    - `properties_endpoint`: dictionary of urls relative to the base url of the api, such as `"Circuit": "/mapped-circuit-properties/{circuit_id}"`. For providing data to a ui_element, see for example: [entity_property_dropdown](components/entity_property_dropdown/entity_property_dropdown.md). Within the dictionary returned by any of these endpoints, a `usability` dictionary should also be defined with booleans which can be used for optionally displaying elements.

See the [Example scan config schema](components/scan_config/scan_config.jsonc)

## Grouping block types

Block classes offered by a `block_dictionary` or `block_union` can name a `block_type_group`, a heading they are listed under in the UI. See [block_dictionary](components/block_dictionary/block_dictionary.md#grouping-the-block-types).

## Hidden elements

Setting `ui_hidden = true` can be used to [hide](components/ui_hidden/ui_hidden.md) any UI element.

## Contributing

[Adding New UI Elements](contributing/adding_new_ui_elements/adding_new_ui_elements.md)

[Writing Validation Scripts](contributing/writing_validation_scripts/writing_validation_scripts.md)