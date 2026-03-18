# Buscador de Trabajo

Este script analiza un currículum en PDF usando IA (Claude de Anthropic) y busca ofertas de trabajo compatibles en sitios chilenos, enfocándose en Antofagasta.

## Instalación

1. Instala las dependencias:
   ```
   pip install -r requirements.txt
   ```

2. Configura tu clave de API de Anthropic:
   ```
   export ANTHROPIC_API_KEY=tu_clave_aqui
   ```

## Uso

Ejecuta el script con la ruta al PDF del currículum:
```
python buscador_job.py ruta/al/curriculum.pdf
```

## Sitios de Trabajo

- GetOnBoard: API pública.
- Empleos Públicos (empleopublico.cl): Placeholder (no API pública encontrada).
- LinkedIn: Placeholder (requiere API key).
- Indeed: Placeholder (requiere API key).
- Trabajando.com: Placeholder (requiere autenticación).
- Computrabajo.cl: Placeholder (requiere autenticación).

## Notas

- Para sitios restringidos, implementa autenticación en las funciones correspondientes.
- El script filtra trabajos basados en habilidades y título extraídos del currículum.