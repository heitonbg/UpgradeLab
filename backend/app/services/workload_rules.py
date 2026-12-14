"""Local hardware planning rules for free-text workloads."""

from dataclasses import dataclass
import re
import unicodedata


@dataclass(frozen=True)
class WorkloadRule:
    label: str
    ram_gb: int
    gpu_priority: bool
    terms: str


RULES = (
    WorkloadRule("Контейнеры и виртуальные машины", 32, False,
                 r"docker|докер\w*|podman|подман|kubernetes|кубернетес|k8s|wsl\s*2?|"
                 r"vmware|virtualbox|hyper\s*v|proxmox|гипервизор\w*|virtualization|виртуализац\w*|виртуальн\w+ машин\w+|virtual machines?"),
    WorkloadRule("Разработка и сборка проектов", 16, False,
                 r"программирован\w*|разработк\w*|компиляц\w*|software development|programming|"
                 r"frontend|backend|фронтенд\w*|бэкенд\w*|compilation|visual studio|vs code|vscode|intellij idea|gradle"),
    WorkloadRule("Мобильная разработка и эмуляторы", 32, False,
                 r"android studio|андроид студи\w*|android emulator|эмулятор\w* андроид\w*|flutter|флаттер"),
    WorkloadRule("Анализ данных", 16, False,
                 r"data analysis|data analytics|анализ данных|pandas|пандас|jupyter|юпитер|power bi|tableau|scikit learn|xgboost|catboost|lightgbm|"
                 r"postgresql|постгрес\w*|clickhouse|кликхаус|баз\w+ данных"),
    WorkloadRule("Обработка фото и 2D-графика", 16, False,
                 r"photoshop|фотошоп\w*|lightroom|лайтрум|capture one|gimp|фотообработк\w*|"
                 r"photo editing|2\s*[dд] график\w*|рисован\w*|график\w*|figma|фигм\w*|illustrator|krita|coreldraw"),
    WorkloadRule("3D-моделирование и рендеринг", 32, True,
                 r"3\s*[dд](?!\s+(?:печат|print))|blender|блендер\w*|cinema 4d|maya|майя|3ds max|houdini|гудини|"
                 r"substance painter|zbrush|unreal engine|анрил\w*|unity|юнити|"
                 r"v ray|vray|octane render|redshift|рендер\w*|rendering"),
    WorkloadRule("САПР и проектирование", 32, False,
                 r"cad|сапр|autocad|автокад\w*|solidworks|солидворкс|revit|ревит|"
                 r"fusion 360|freecad|компас 3\s*[dд]|sketchup|скетчап|инженерн\w+ моделирован\w*"),
    WorkloadRule("Видеомонтаж и эффекты", 32, True,
                 r"монтаж\w*|видеомонтаж\w*|video editing|davinci resolve|davinci|давинчи|"
                 r"premiere(?: pro)?|премьер про|after effects|афтер эффектс|vegas pro|capcut|капкут|color grading|цветокоррекц\w*"),
    WorkloadRule("Локальные языковые модели", 32, True,
                 r"ollama|оллам\w*|lm studio|лм студи\w*|llama\s*cpp|llama|лама|llm|ллм|"
                 r"lobe chat|jan ai|gpt4all|koboldcpp|open webui|vllm|text generation webui|"
                 r"deepseek|дипсик|qwen|квен|mistral|мистраль|gemma|локальн\w+ (?:ии|модел\w+)|"
                 r"local (?:ai|llms?)|rag|retrieval augmented generation"),
    WorkloadRule("Генерация изображений", 32, True,
                 r"stable diffusion|стейбл? дифф[ьу]юж\w*|automatic1111|a1111|comfyui|комфи\s*юи|"
                 r"sdxl|stable swarm|swarmui|invokeai|fooocus|flux(?:\s*1)?|флакс|"
                 r"controlnet|контролнет|image generation|генераци\w+ изображен\w+"),
    WorkloadRule("Генерация видео и ИИ-апскейлинг", 32, True,
                 r"wan\s*2(?:\s*[12])?|hunyuanvideo|cogvideox|ltx\s*video|framepack|animatediff|"
                 r"topaz video ai|topaz photo ai|топаз|chainner|realesrgan|"
                 r"ai video generation|генераци\w+ видео|ии апскейл\w*|видео апскейл\w*"),
    WorkloadRule("Распознавание и синтез речи", 16, True,
                 r"whisper(?:\s*cpp)?|faster whisper|виспер|вхиспер|whisperx|silero|силеро|"
                 r"piper tts|coqui tts|xtts|kokoro tts|so vits svc|rvc voice conversion|suno bark|"
                 r"speech to text|text to speech|транскрибаци\w*|распознаван\w+ реч\w*|синтез\w* реч\w*"),
    WorkloadRule("Обучение моделей и GPU-вычисления", 32, True,
                 r"cuda|rocm|pytorch|пайторч|tensorflow|тензорфлоу|jax|hugging face|"
                 r"fine tuning|файнтюн\w*|дообуч\w*|"
                 r"qlora|lora training|kohya|unsloth|peft|нейросет\w*|нейронк\w*|"
                 r"machine learning|deep learning|машинн\w+ обучен\w*"),
    WorkloadRule("Запись и трансляции", 16, False,
                 r"obs(?: studio)?|обс|стрим\w*|streaming|трансляц\w*|screen recording|запись экрана"),
    WorkloadRule("Звук и музыка", 16, False,
                 r"аудиомонтаж\w*|звукозапис\w*|audio production|music production|ableton(?: live)?|эйблтон|"
                 r"fl studio|фл студи\w*|reaper|рипер|cubase|кубейс|pro tools"),
    WorkloadRule("Офис и учёба", 8, False,
                 r"офис\w*|уч[её]б\w*|excel|эксель|microsoft word|libreoffice|браузер\w*|"
                 r"office work|spreadsheets?|видеозвон\w*|zoom|зум"),
    WorkloadRule("Оркестровые библиотеки и большие аудиопроекты", 32, False,
                 r"kontakt|контакт\s*\d+|spectrasonics|omnisphere|keyscape|spitfire audio|"
                 r"vienna symphonic library|eastwest hollywood orchestra|orchestral template|"
                 r"оркестров\w+ библиотек\w+|больш\w+ аудиопроект\w*"),
    WorkloadRule("Диджеинг и живые выступления", 16, False,
                 r"rekordbox|рекордбокс|serato dj|traktor pro|virtualdj|mixxx|"
                 r"live looping|диджеинг|диджейск\w+ сет\w*"),
    WorkloadRule("Графический дизайн и вёрстка", 16, False,
                 r"indesign|индизайн|affinity designer|affinity publisher|inkscape|инкскейп|"
                 r"quarkxpress|scribus|desktop publishing|полиграфи\w*|верстк\w+ (?:журнал\w*|книг\w*)"),
    WorkloadRule("Анимация и композитинг", 32, True,
                 r"nuke|нук студио|blackmagic fusion|natron|toon boom|adobe animate|"
                 r"tvpaint|moho|композитинг\w*|motion design|моушн дизайн|анимаци\w*"),
    WorkloadRule("Архитектурная визуализация", 32, True,
                 r"twinmotion|lumion|люмион|enscape|d5 render|corona render(?:er)?|"
                 r"архвиз\w*|архитектурн\w+ визуализац\w+"),
    WorkloadRule("Платы и электроника", 16, False,
                 r"kicad|кикад|altium(?: designer)?|альтиум|ltspice|proteus|easyeda|"
                 r"pcb design|печатн\w+ плат\w*|схемотехник\w*"),
    WorkloadRule("Разработка игр", 32, True,
                 r"unity|юнити|unreal engine|анрил\w*|godot|годот|game maker|"
                 r"gamedev|game development|геймдев\w*|разработк\w+ игр"),
    WorkloadRule("Геоданные и фотограмметрия", 32, True,
                 r"qgis|arcgis(?: pro)?|arc map|гис|геоданн\w*|agisoft metashape|"
                 r"realitycapture|realityscan|meshroom|pix4d|фотограмметри\w*"),
    WorkloadRule("Симуляции и инженерные расчёты", 32, False,
                 r"ansys|ансис|abaqus|comsol|openfoam|simulink|matlab|матлаб|"
                 r"cfd|finite element analysis|метод конечных элементов|гидродинамик\w*"),
    WorkloadRule("Большие данные и локальные базы", 32, False,
                 r"apache spark|pyspark|duckdb|dask|clickhouse|кликхаус|"
                 r"big data|больш\w+ данн\w+|data engineering|локальн\w+ хранилищ\w+ данных"),
    WorkloadRule("Кодирование и обработка видео", 16, False,
                 r"ffmpeg|ффмпег|handbrake|хендбрейк|shutter encoder|vapoursynth|"
                 r"транскодирован\w*|перекодирован\w* видео|video transcoding|video encoding"),
    WorkloadRule("Тестирование и автоматизация", 16, False,
                 r"selenium|селениум|playwright|плейврайт|cypress|pytest|"
                 r"automated testing|автотест\w*|нагрузочн\w+ тест\w*|jmeter"),
    WorkloadRule("Печать и обработка 3D-моделей", 16, False,
                 r"prusa slicer|prusaslicer|ultimaker cura|orcaslicer|bambu studio|chitubox|"
                 r"lychee slicer|3\s*[dд] печат\w*|3\s*d print\w*|слайсер\w*"),
    WorkloadRule("Домашний сервер и медиатека", 16, False,
                 r"plex|jellyfin|джеллифин|emby|home assistant|хоум ассистент|truenas|"
                 r"unraid|домашн\w+ сервер\w*|медиасервер\w*|home lab|homelab"),
    WorkloadRule("Учебные лаборатории по сетям", 32, False,
                 r"gns3|eve ng|packet tracer|сетев\w+ лаб\w*|network lab\w*"),
    WorkloadRule("VR-разработка и VR-сценарии", 32, True,
                 r"steamvr|openxr|virtual reality|vrchat|мета квест|виртуальн\w+ реальност\w*|"
                 r"vr development|vr разработк\w*|vr игры"),
    WorkloadRule("Научные данные и обработка изображений", 32, False,
                 r"fiji imagej|imagej|napari|cellprofiler|freesurfer|"
                 r"astrophotography|астрофотографи\w*|pixinsight|siril|микроскопи\w*"),
)
COMPILED_RULES = tuple((rule, re.compile(r"(?<!\w)(?:" + rule.terms + r")(?!\w)")) for rule in RULES)


def active_workload_text(description: str) -> str:
    normalized = unicodedata.normalize("NFKC", description).casefold().replace("ё", "е")
    # Split off a negated clause only when it starts with a recognized task.
    clauses = re.split(r"[,;!?\n]+|(?<!\d)\.|\.(?!\d)|(?<!\w)(?:но|зато|but)(?!\w)", normalized)
    included = []
    for clause in clauses:
        prefix, *tail = re.split(r"\b(?:без|without|не\s+использую|не\s+нуж(?:ен|на|но|ны))\b\s*",
                                clause, maxsplit=1)
        excluded_task = tail and (any(pattern.match(tail[0]) for _, pattern in COMPILED_RULES)
                                  or re.match(r'optix\b|hip\b|oneapi\b|gpu\s+pass[ -]?through\b|проброс\w*\s+(?:gpu|видеокарт)', tail[0]))
        included.append(prefix if excluded_task else clause)
    return ' '.join(included)


def detect_workloads(description: str) -> tuple[WorkloadRule, ...]:
    text = " ".join(re.findall(r"[^\W_]+", active_workload_text(description)))
    return tuple(rule for rule, pattern in COMPILED_RULES if pattern.search(text))
