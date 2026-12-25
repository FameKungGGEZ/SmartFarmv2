/************************************************************
 * SmartFarm Cloud Camera - AI Thinker ESP32-CAM + OV2640
 * Camera role ONLY: capture JPEG and POST bytes to website.
 * No crop, OpenCV, AI, database, or result-image processing.
 ************************************************************/
#include "esp_camera.h"
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <time.h>
#include "secrets.h"

// AI Thinker ESP32-CAM pin map
#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27
#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5
#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22

const uint32_t CAPTURE_INTERVAL_MS = 10000;
const uint32_t RETRY_INTERVAL_MS = 5000;
uint32_t nextCaptureAt = 0;

bool initCamera() {
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0; c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0=Y2_GPIO_NUM; c.pin_d1=Y3_GPIO_NUM; c.pin_d2=Y4_GPIO_NUM; c.pin_d3=Y5_GPIO_NUM;
  c.pin_d4=Y6_GPIO_NUM; c.pin_d5=Y7_GPIO_NUM; c.pin_d6=Y8_GPIO_NUM; c.pin_d7=Y9_GPIO_NUM;
  c.pin_xclk=XCLK_GPIO_NUM; c.pin_pclk=PCLK_GPIO_NUM; c.pin_vsync=VSYNC_GPIO_NUM; c.pin_href=HREF_GPIO_NUM;
  c.pin_sccb_sda=SIOD_GPIO_NUM; c.pin_sccb_scl=SIOC_GPIO_NUM;
  c.pin_pwdn=PWDN_GPIO_NUM; c.pin_reset=RESET_GPIO_NUM;
  c.xclk_freq_hz=20000000; c.pixel_format=PIXFORMAT_JPEG;
  // UXGA (1600x1200) for clearer Original images when PSRAM is present.
  // Lower to SVGA/VGA if uploads are too large or Wi-Fi cannot keep up.
  if (psramFound()) {
    c.frame_size=FRAMESIZE_UXGA; c.jpeg_quality=10; c.fb_count=1;
    c.fb_location=CAMERA_FB_IN_PSRAM; c.grab_mode=CAMERA_GRAB_WHEN_EMPTY;
  } else {
    c.frame_size=FRAMESIZE_SVGA; c.jpeg_quality=12; c.fb_count=1;
    c.fb_location=CAMERA_FB_IN_DRAM; c.grab_mode=CAMERA_GRAB_WHEN_EMPTY;
  }
  esp_err_t e=esp_camera_init(&c);
  if(e!=ESP_OK){Serial.printf("Camera init error: 0x%x\n",e);return false;}
  sensor_t *s=esp_camera_sensor_get();
  if(s){s->set_brightness(s,0);s->set_contrast(s,1);s->set_saturation(s,0);}
  return true;
}

bool connectWiFi(){
  if(WiFi.status()==WL_CONNECTED)return true;
  WiFi.mode(WIFI_STA); WiFi.begin(WIFI_SSID,WIFI_PASSWORD);
  Serial.print("Connecting WiFi"); uint32_t t=millis();
  while(WiFi.status()!=WL_CONNECTED && millis()-t<20000){delay(400);Serial.print('.');}
  Serial.println(); if(WiFi.status()==WL_CONNECTED){Serial.print("IP: ");Serial.println(WiFi.localIP());return true;} return false;
}

String isoTime(){
  time_t now=time(nullptr); if(now<1700000000)return "uptime-"+String(millis());
  struct tm t; gmtime_r(&now,&t); char b[32]; strftime(b,sizeof(b),"%Y-%m-%dT%H:%M:%SZ",&t); return String(b);
}

bool captureAndSend(){
  camera_fb_t *fb=esp_camera_fb_get();
  if(!fb){Serial.println("CAPTURE FAILED");return false;}
  Serial.printf("Captured Original: %u bytes, %ux%u\n",(unsigned)fb->len,fb->width,fb->height);
  if(WiFi.status()!=WL_CONNECTED){esp_camera_fb_return(fb);return false;}
  HTTPClient http; http.setTimeout(25000);
  int code;
  String body;
  if (String(SERVER_URL).startsWith("https://")) {
    WiFiClientSecure client;
    // Prototype setting. For production, install and validate your host CA certificate.
    client.setInsecure();
    if(!http.begin(client,SERVER_URL)){esp_camera_fb_return(fb);return false;}
    http.addHeader("Content-Type","image/jpeg");
    http.addHeader("X-Camera-Token",CAMERA_TOKEN);
    http.addHeader("X-Capture-Time",isoTime());
    code=http.POST(fb->buf,fb->len);
    body=http.getString();
    http.end();
  } else {
    WiFiClient client;
    if(!http.begin(client,SERVER_URL)){esp_camera_fb_return(fb);return false;}
    http.addHeader("Content-Type","image/jpeg");
    http.addHeader("X-Camera-Token",CAMERA_TOKEN);
    http.addHeader("X-Capture-Time",isoTime());
    code=http.POST(fb->buf,fb->len);
    body=http.getString();
    http.end();
  }
  Serial.printf("Server HTTP: %d\n",code); if(body.length())Serial.println(body);
  esp_camera_fb_return(fb);
  return code>=200 && code<300;
}

void setup(){
  Serial.begin(115200); delay(800); Serial.println("SMARTFARM CAMERA ONLY");
  if(!initCamera()){Serial.println("Restarting after camera init failure");delay(3000);ESP.restart();}
  connectWiFi(); configTime(0,0,"pool.ntp.org","time.google.com");
  nextCaptureAt=millis()+1500; Serial.println("Ready. Target capture interval: 10 seconds.");
}

void loop(){
  if(WiFi.status()!=WL_CONNECTED){connectWiFi();delay(200);return;}
  if((int32_t)(millis()-nextCaptureAt)>=0){
    bool ok=captureAndSend();
    // Wait 10 s after a successful upload. If upload takes longer, actual cadence is longer.
    nextCaptureAt=millis()+(ok?CAPTURE_INTERVAL_MS:RETRY_INTERVAL_MS);
    Serial.println(ok?"Upload accepted; next capture in ~10s":"Upload failed; retry in ~5s");
  }
  delay(30);
}
