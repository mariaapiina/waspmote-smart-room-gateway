#include <WaspSensorEvent_v30.h>
#include <WaspXBee802.h>
#include <WaspFrame.h>

// Indirizzo MAC del ricevitore (usa "000000000000FFFF" se vuoi trasmettere in Broadcast)
char RX_ADDRESS[] = "0013A20040C240DA";

// Identificativo univoco del Waspmote
char WASPMOTE_ID[] = "Stanza_01";

// Parametri di rete 802.15.4
uint8_t panID[2] = {0x12, 0x34};
uint8_t channel = 0x0C;

// Sensore PIR collegato al SOCKET_1 della Events Board v3.0
pirSensorClass pir(SOCKET_1);

uint8_t pirState = 0;
uint8_t luceStato = 0;
uint8_t condizionatoreStato = 0;
uint8_t error = 0;

char luceMsg[8];
char acMsg[6];

void setup()
{
  USB.ON();
  USB.println(F("Avvio nodo Waspmote Smart Stanza"));

  frame.setID(WASPMOTE_ID);
  Events.ON();

  // Inizializzazione e configurazione rete XBee
  xbee802.ON();
  xbee802.setPAN(panID);
  xbee802.setChannel(channel);
}

void loop()
{
  pirState = pir.readPirSensor();

  if (pirState == HIGH)
  {
    USB.println(F("Presenza Rilevata, accensione luce e condizionatore"));

    // LED Rosso (Luce) e LED Verde (Condizionatore)
    Utils.setLED(LED0, LED_ON);
    Utils.setLED(LED1, LED_ON);

    luceStato = 1;
    condizionatoreStato = 1;
  }
  else
  {
    USB.println(F("Nessuna presenza"));

    Utils.setLED(LED0, LED_OFF);
    Utils.setLED(LED1, LED_OFF);

    luceStato = 0;
    condizionatoreStato = 0;
  }

  strcpy(luceMsg, luceStato ? "LUCE:1" : "LUCE:0");
  strcpy(acMsg, condizionatoreStato ? "AC:1" : "AC:0");

  // Creazione del pacchetto ASCII
  frame.createFrame(ASCII);
  frame.addSensor(SENSOR_EVENTS_PIR, pirState);
  frame.addSensor(SENSOR_STR, luceMsg);
  frame.addSensor(SENSOR_STR, acMsg);
  frame.addSensor(SENSOR_BAT, PWR.getBatteryLevel());

  // Stampa di debug del frame sul Serial Monitor locale
  frame.showFrame();

  // Invio pacchetto
  error = xbee802.send(RX_ADDRESS, frame.buffer, frame.length);

  if (error == 0)
  {
    USB.println(F("Inviato con successo al Gateway!"));
  }
  else
  {
    USB.print(F("Errore di trasmissione XBee! Codice: "));
    USB.println(error, DEC);
  }

  delay(500);
}
