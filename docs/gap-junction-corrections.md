# Gap junction corrections

A biophysical population can carry per-cell gap junction corrections, `gj_g_pas` and `gj_holding_current`, in its `dynamics_params` (SONATA extension, "Gap junction corrections"). The simulator applies them when the circuit's electrical edges are instantiated, so that each coupled cell keeps the input resistance and resting potential it has without gap junctions.
The corrections are calibrated without any holding input, and against each cell's holding current, threshold current and input conductance, which are calibrated without gap junctions.

A NEURON circuit simulation is therefore refused at generation if a stimulus that depends on those per-cell values targets a cell with corrections:

- `HyperpolarizingCurrentClampSomaticStimulus`, which injects the holding current.
- The stimuli relative to the threshold current: `RelativeConstantCurrentClampSomaticStimulus`, `RelativeLinearCurrentClampSomaticStimulus`, `RelativeNormallyDistributedCurrentClampSomaticStimulus`, `SubthresholdCurrentClampSomaticStimulus` and `RelativeOrnsteinUhlenbeckCurrentSomaticStimulus`.
- `RelativeOrnsteinUhlenbeckConductanceSomaticStimulus`, relative to the input conductance.

The error names the stimuli and the number of corrected cells each targets, and states that using them requires recalibrating the gap junction corrections.
Stimuli with absolute amplitudes are allowed, and so are the stimuli above on cells without corrections (NaN values).
A stimulus marks this dependence with the class variable `uses_cell_calibration`; a stimulus targeting morphology locations counts as targeting every cell of the default population.

Cells have corrections if they have a finite `gj_g_pas` or `gj_holding_current` and the circuit config declares an `electrical` edge population (`obi_one/scientific/library/gap_junction_corrections.py`).
Generation stages no edge files, so only the edge population types in the config are read.
