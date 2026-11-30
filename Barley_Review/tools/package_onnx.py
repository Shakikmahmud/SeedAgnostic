"""Bundle your already-trained ONNX graph; no architecture or weights are created."""
from pathlib import Path
import argparse
import json
import sys
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from reviewer.models import validate_manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--graph',type=Path,required=True)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--output',type=Path,default=Path('own_barley_model.zip'))
    args=parser.parse_args()
    model=validate_manifest(json.loads(args.manifest.read_text(encoding='utf-8')))
    if model['adapter']!='onnx_image_v1':parser.error('This helper packages an onnx_image_v1 manifest.')
    if not args.graph.is_file():parser.error('The graph file does not exist.')
    if args.graph.stat().st_size>256*1024**2:parser.error('The embedded graph exceeds 256 MB.')
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(args.output,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('model.json',json.dumps(model,indent=2))
        archive.write(args.graph,'model.onnx')
    if args.output.stat().st_size>120*1024**2:
        args.output.unlink();parser.error('The compressed bundle exceeds the 120 MB upload limit.')
    print('Saved '+str(args.output.resolve()))
    print('Upload in Models. Install requirements-onnx.txt for compatibility validation and CPU inference.')


if __name__=='__main__':main()
