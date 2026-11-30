# BarleyEdge

BarleyEdge captures time-stamped images of individual seeds on a Raspberry Pi. Barley Review imports those observations, keeps each seed’s history together, and lets researchers annotate images and train models on reviewed data.

| Application | Purpose | Where it runs |
| --- | --- | --- |
| [Barley Edge 0.5.2](barley_edge/README.md) | Acquire tray images, extract seed RGB crops and masks, verify positions, and upload reviewed captures | Raspberry Pi with a camera |
| [Barley Review 1.2.1](Barley_Review/README.md) | Import local images or sync from private Supabase Storage, compare observations, save annotations, and prepare reviewed training data | A local workstation |

## Get started

Open the [user guide](USER_GUIDE.md) for setup commands and an end-to-end walkthrough. To try the reviewer without a camera or cloud account, install it and select **Explore the supplied tray**. To try segmentation on the Pi, select **Test supplied tray photo** in the capture console. Both examples use demonstration timestamps.

## How observations stay linked

The experiment, tray number, row and column identify a seed across captures. Each capture records experiment day and time. Barley Review ties an annotation to the selected RGB version and retains conflicting versions for review. Its built-in three-state classifier trains only after the user approves a prepared dataset revision. Compatible externally fitted models can be uploaded for inference. The repository supplies example images and model contracts. Researchers supply their own annotations and fitted models.

## Repository contents

| Path | Contents |
| --- | --- |
| `barley_edge/` | Capture, segmentation, upload, receiver and capture tests |
| `Barley_Review/` | Local review, annotation, training, model adapters and review tests |
| [USER_GUIDE.md](USER_GUIDE.md) | Installation, capture, review, training and data management |

See the [Storage format](barley_edge/docs/CLOUD_SCHEMA.md), [model integration contract](Barley_Review/MODEL_CONTRACT.md), and [RBF SVM adapter](Barley_Review/docs/RBF_SVM.md) for interface details. The [capture tests](barley_edge/docs/VALIDATION.md) and [review tests](Barley_Review/docs/VALIDATION.md) run separately from their application directories.
