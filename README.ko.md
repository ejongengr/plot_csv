# plot_csv

[English](README.md) | **한국어**

`run_plotcsv.py`는 PyQt6와 pyqtgraph로 만든, 대용량 CSV 파일용 빠른 CSV 뷰어/플로터입니다. **Windows**와 **Ubuntu(Linux)**에서 실행됩니다.

![screenshot](docs/screenshot.png)

## 기능

- **File > Open**: CSV 하나당 탭 하나, 모든 파일의 곡선을 한 플롯에 겹쳐서 표시
- 컬럼별 곡선 켜기/끄기 (처음 표시할 때 곡선을 생성하는 lazy 방식)
- 드래그 가능한 마커 2개(빨강/파랑)와 X/Y, dX/dY 표시
- X축을 행 인덱스 또는 임의의 컬럼으로 지정, 타임스탬프 축 옵션
- Auto Fit Height (보이는 X 구간에 맞춰 Y축 자동 조절)
- **보조(오른쪽) Y축** (v2.2): 파일 트리에서 컬럼을 우클릭하고 **Y Axis: Right**를 체크하면, 스케일이나 단위가 다른 곡선을 두 번째 Y축에 그릴 수 있습니다. 오른쪽 축은 필요할 때만 표시되며, 설정은 `.plotcsv` 프로젝트 파일에 저장됩니다
- 프로젝트 파일(`.plotcsv`) 저장/열기: 파일, 선택한 컬럼, 색상, 창 배치를 기억

### 대용량 파일 처리

- polars가 설치되어 있으면 polars 파서 사용 (없으면 pandas)
- 컬럼을 float32로 저장
- 경로/수정시간/크기를 키로 하는 Parquet 캐시 사용으로 재오픈이 거의 즉시 (`~/.plotcsv_cache`)
- 이동/확대 시 pyqtgraph 자동 다운샘플링 및 화면 밖 클리핑

## 요구 사항

- Python 3.9 이상 (3.12에서 테스트)
- [requirements.txt](requirements.txt)의 패키지: PyQt6, pyqtgraph, numpy, pandas, pyarrow
- 선택: 매우 큰 파일의 빠른 파싱을 위한 `polars`

## 설치 및 실행

### Ubuntu

```bash
sudo apt install python3-venv libxcb-cursor0   # Qt 6.5 이상에서 libxcb-cursor0 필요
git clone https://github.com/ejongengr/plot_csv.git
cd plot_csv
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run_plotcsv.py examples/sample1.csv
```

### Windows (PowerShell / cmd)

```bat
git clone https://github.com/ejongengr/plot_csv.git
cd plot_csv
py -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run_plotcsv.py examples\sample1.csv
```

## 사용법

```
python run_plotcsv.py [datafile] [-t] [--no-cache] [--version]
```

| 옵션 | 의미 |
| --- | --- |
| `datafile` | 열 CSV 파일 (선택, File > Open으로도 가능) |
| `-t` | 데이터 전치(transpose) |
| `--no-cache` | Parquet 캐시를 읽지도 쓰지도 않음 |

예제 프로젝트는 File > Open Project에서 `examples/sample_prj.plotcsv`를 여세요. 프로젝트 안의 파일 경로는 상대경로일 수 있으며, 프로젝트 파일이 있는 폴더 기준으로 해석됩니다.

### 테스트 신호 생성

```
python gen_signals.py [--f-sig 10e6] [--fs 125e6] [--periods 10] [--amp 0.9] [--noise 0.05] [--out-dir DIR]
```

뷰어를 시험해 볼 수 있는 잡음 섞인 `sine_*.csv` / `cos_*.csv` 파일을 생성합니다.

## 저장소 구성

| 경로 | 설명 |
| --- | --- |
| `run_plotcsv.py` | 뷰어 본체 |
| `gen_signals.py` | 테스트 CSV 생성기 |
| `waveform.png` | 앱 아이콘 (`run_plotcsv.py`와 같은 폴더에 있어야 함) |
| `examples/` | 샘플 CSV 및 프로젝트 파일 |
| `docs/` | 스크린샷 |

## 참고

- Ubuntu에서 개발·검증했습니다. Windows 전용 코드(`ctypes.windll`을 통한 작업표시줄 아이콘)는 예외 처리되어 있어 다른 플랫폼에서는 조용히 무시됩니다.

## 라이선스

[MIT](LICENSE)
