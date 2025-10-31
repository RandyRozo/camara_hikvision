from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse
import xml.etree.ElementTree as ET
import os
from datetime import datetime
import uvicorn
import json

app = FastAPI()

UPLOAD_DIR = "evidencias_hikvision"
os.makedirs(UPLOAD_DIR, exist_ok=True)

def xml_to_dict(element):
    """Convierte un elemento XML a diccionario recursivamente, removiendo namespaces"""
    result = {}
    
    # Remover namespace del tag si existe
    tag = element.tag
    if '}' in tag:
        tag = tag.split('}')[1]  # Obtener solo la parte después del namespace
    
    # Si el elemento tiene atributos, los incluimos
    if element.attrib:
        result['@attributes'] = element.attrib
    
    # Si el elemento tiene texto y no tiene hijos
    if element.text and len(element) == 0:
        text = element.text.strip() if element.text else None
        # Si solo tiene texto y no tiene atributos, retornamos directamente el texto
        if not element.attrib and text:
            return text
        elif text:
            result['text'] = text
    
    # Procesar todos los elementos hijos
    for child in element:
        child_tag = child.tag
        if '}' in child_tag:
            child_tag = child_tag.split('}')[1]  # Remover namespace
            
        child_data = xml_to_dict(child)
        
        # Si ya existe este tag, lo convertimos en lista
        if child_tag in result:
            if not isinstance(result[child_tag], list):
                result[child_tag] = [result[child_tag]]
            result[child_tag].append(child_data)
        else:
            result[child_tag] = child_data
    
    # Si result está vacío pero el elemento tiene texto, devolver el texto
    if not result and element.text:
        return element.text.strip() if element.text else None
    
    return result

@app.get("/metrics")
async def metrics():
    return "ok"

@app.post("/events")
async def receive_event(request: Request):
    """
    Recibe los eventos enviados por cámaras Hikvision:
    - XML con datos ANPR
    - Imágenes JPG (solo guardamos detectionPicture)
    """
    print("📥 EVENTO HIKVISION")
    print("=" * 50)
    
    try:
        # Leer el body completo
        body_bytes = await request.body()
        body_text = body_bytes.decode('latin-1')
        
        # Extraer el boundary del Content-Type
        content_type = request.headers.get("content-type", "")
        if "boundary=" not in content_type:
            raise HTTPException(status_code=400, detail="No boundary found in Content-Type")
            
        boundary = content_type.split("boundary=")[1]
        full_boundary = f"--{boundary}"
        
        # Variables para almacenar los datos extraídos
        anpr_data = {}
        plate = None
        timestamp = None
        confidence = None
        saved_image = None
        
        # Procesar cada parte del multipart
        parts = body_text.split(full_boundary)
        
        for part in parts:
            if 'filename="' not in part:
                continue
                
            # Extraer el nombre del archivo
            filename_start = part.find('filename="') + 10
            filename_end = part.find('"', filename_start)
            filename = part[filename_start:filename_end]
            
            # Extraer el contenido (después de los headers)
            content_start = part.find("\r\n\r\n") + 4
            if content_start < 4:
                continue
                
            # El contenido termina antes del siguiente boundary
            content_end = part.find(f"\r\n{full_boundary}", content_start)
            if content_end == -1:
                content_end = part.find(f"\r\n--{boundary}--", content_start)
            
            if content_end == -1:
                content = part[content_start:].rstrip('\r\n')
            else:
                content = part[content_start:content_end]
            
            # Procesar XML
            if filename == "anpr.xml":
                try:
                    # DEBUG: Imprimir el XML crudo
                    print("\n🔍 XML CRUDO:")
                    print("-" * 40)
                    print(content[:1000])  # Primeros 1000 caracteres
                    print("-" * 40)
                    
                    # Parsear el XML
                    root = ET.fromstring(content)
                    
                    # Convertir XML a diccionario (sin namespaces)
                    root_tag = root.tag
                    if '}' in root_tag:
                        root_tag = root_tag.split('}')[1]
                    anpr_data = {root_tag: xml_to_dict(root)}
                    
                    # DEBUG: Imprimir el JSON resultante
                    print("\n🔍 JSON RESULTANTE (sin namespaces):")
                    print("-" * 40)
                    print(json.dumps(anpr_data, indent=2, ensure_ascii=False))
                    print("-" * 40)
                    
                    # Extraer datos de la estructura Hikvision
                    # La estructura es: EventNotificationAlert -> ANPR -> licensePlate
                    event_data = anpr_data.get('EventNotificationAlert', {})
                    
                    # Timestamp está en el nivel principal
                    timestamp = event_data.get('dateTime', '')
                    
                    # Los datos ANPR están anidados
                    anpr_section = event_data.get('ANPR', {})
                    plate = anpr_section.get('licensePlate', '')
                    confidence = anpr_section.get('confidenceLevel', '')
                    
                    # Si la placa es "unknown", tratarla como None
                    if plate == 'unknown':
                        plate = None
                    
                    # Información adicional útil
                    vehicle_type = anpr_section.get('vehicleType', '')
                    direction = anpr_section.get('direction', '')
                    channel_name = event_data.get('channelName', '')
                    
                    print("\n✅ DATOS EXTRAÍDOS:")
                    print(f"  ➝ Placa: {plate if plate else 'No detectada'}")
                    print(f"  ➝ Confianza: {confidence}%")
                    print(f"  ➝ Timestamp: {timestamp}")
                    print(f"  ➝ Tipo vehículo: {vehicle_type}")
                    print(f"  ➝ Dirección: {direction}")
                    print(f"  ➝ Cámara: {channel_name}")
                    
                    # Guardar JSON completo para referencia
                    if plate:
                        json_filename = f"{UPLOAD_DIR}/{plate}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
                        with open(json_filename, "w", encoding='utf-8') as f:
                            json.dump(anpr_data, f, indent=2, ensure_ascii=False)
                        print(f"💾 Datos JSON guardados: {json_filename}")
                    
                except Exception as e:
                    print(f"❌ Error procesando XML: {e}")
                    print(f"Contenido XML: {content[:200]}...")  # Debug
            
            # Guardar SOLO la imagen de detección
            elif filename in ["detectionPicture.jpg", "pedestrianDetectionPicture.jpg"]:
                try:
                    # Convertir el contenido a bytes
                    image_bytes = content.encode('latin-1')
                    
                    # Generar nombre de archivo con placa si está disponible
                    if plate:
                        img_filename = f"{UPLOAD_DIR}/{plate}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
                    else:
                        # Si no hay placa, usar timestamp
                        img_filename = f"{UPLOAD_DIR}/detection_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
                    
                    # Guardar la imagen
                    with open(img_filename, "wb") as f:
                        f.write(image_bytes)
                    
                    saved_image = img_filename
                    print(f"💾 Imagen de detección guardada: {img_filename}")
                    
                except Exception as e:
                    print(f"⚠️ Error guardando imagen: {e}")
        
        print("=" * 50)
        
        # Respuesta similar a la del endpoint de Vidar
        response_data = {
            "status": "ok",
            "plate": plate if plate else "No detectada",
            "timestamp": timestamp,
            "confidence": confidence if confidence else "0",
            "image": saved_image,
            "vehicle_type": vehicle_type if 'vehicle_type' in locals() else None,
            "direction": direction if 'direction' in locals() else None,
            "channel": channel_name if 'channel_name' in locals() else None,
            "raw_data": anpr_data  # Datos completos del XML convertidos a JSON
        }
        
        return JSONResponse(content=response_data)
        
    except Exception as e:
        print(f"💥 Error general: {e}")
        return JSONResponse(
            status_code=500,
            content={
                "status": "error",
                "message": str(e)
            }
        )

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)