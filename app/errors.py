"""Typed domain errors. The HTTP mapping lives in app.main."""


class VerbatimError(Exception):
    """Base class for all domain errors."""


class JobNotFound(VerbatimError):
    """Unknown job id. -> 404"""


class ChunkNotFound(VerbatimError):
    """Unknown chunk index for the job. -> 404"""


class ResourceNotFound(VerbatimError):
    """A job sub-resource (export file, audio track) does not exist. -> 404"""


class BadSrt(VerbatimError):
    """Uploaded SRT is empty, undecodable, or unparseable. -> 400"""


class MediaError(VerbatimError):
    """Media probing/extraction failed (also: no audio stream, ffmpeg
    unavailable). During background processing this becomes job status
    'error' rather than an HTTP response."""


class NotAllFinished(VerbatimError):
    """Export requested before every chunk is marked finished. -> 409"""


class JobBusy(VerbatimError):
    """Operation not valid for the job's current status (e.g. delete while
    processing, reprocess while not in error). -> 409"""


class InvalidInput(VerbatimError):
    """Semantically invalid request payload (e.g. cue not in chunk,
    position out of range). -> 422"""
