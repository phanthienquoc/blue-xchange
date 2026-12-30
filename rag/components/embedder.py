from typing import Iterator

import numpy as np

MODEL = "Xenova/multilingual-e5-small"


class FastEmbedder:
    """Runs multilingual-e5-small on this machine's CPU, so posts are not sent anywhere to be indexed."""

    name = "e5-small-q8"

    def __init__(self):
        from fastembed import TextEmbedding
        from fastembed.common.model_description import ModelSource, PoolingType

        if not any(model["model"] == MODEL for model in TextEmbedding.list_supported_models()):
            TextEmbedding.add_custom_model(
                model=MODEL, pooling=PoolingType.MEAN, normalization=True,
                sources=ModelSource(hf=MODEL), dim=384, model_file="onnx/model_quantized.onnx",
            )
        self._model = TextEmbedding(MODEL)

    # The model is trained with these two prefixes; without them search gets worse.
    def documents(self, texts: list[str]) -> Iterator[np.ndarray]:
        for vector in self._model.embed([f"passage: {text}" for text in texts], batch_size=16):
            yield _unit(vector)

    def query(self, text: str) -> np.ndarray:
        return _unit(next(iter(self._model.embed([f"query: {text}"]))))


def _unit(vector: np.ndarray) -> np.ndarray:
    return (vector / np.linalg.norm(vector)).astype(np.float32)
