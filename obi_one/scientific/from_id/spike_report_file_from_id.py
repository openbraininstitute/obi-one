from entitysdk.models import SpikeReportFile

from obi_one.core.entity_from_id import EntityFromID


class SpikeReportFileFromID(EntityFromID[SpikeReportFile]):
    _entitysdk_type: type[SpikeReportFile] = SpikeReportFile
