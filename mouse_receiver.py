import socket
from pynput.controller import Controller

# Inicializace ovladače myši
mouse = Controller()

# Síťové nastavení pro příjem paketů
LISTEN_IP = "0.0.0.0"  # Naslouchat na všech rozhraních
LISTEN_PORT = 50005

# Rozlišení cílového monitoru (kam se myš má "teleportovat")
TARGET_SCREEN_WIDTH = 3440
TARGET_SCREEN_HEIGHT = 1440

def start_receiver():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((LISTEN_IP, LISTEN_PORT))
    
    print(f"Spuštěn KVM přijímač na portu {LISTEN_PORT}...")
    print("Čekám na signál o přejetí okraje z druhého počítače...")

    while True:
        data, addr = sock.recvfrom(1024)
        message = data.decode('utf-8')
        print( přijat paket od {addr}: {message}")
        
        if "EDGE_CROSS:" in message:
            direction = message.split(":")[1]
            handle_edge_crossing(direction)

def handle_edge_crossing(direction):
    """Převezme kurzor a teleportuje ho na opačnou stranu obrazovky"""
    current_pos = mouse.position
    print(f"Kurzor přechází z {direction}. Aktuální pozice: {current_pos}")

    # Logika přechodu: pokud kurzor vyjel vpravo na PC 1, objeví se vlevo na PC 2
    if direction == "RIGHT":
        # Teleport na levý okraj druhé obrazovky
        mouse.position = (10, current_pos[1])
    elif direction == "LEFT":
        # Teleport na pravý okraj druhé obrazovky
        mouse.position = (TARGET_SCREEN_WIDTH - 10, current_pos[1])
    elif direction == "TOP":
        # Teleport na spodní okraj
        mouse.position = (current_pos[0], TARGET_SCREEN_HEIGHT - 10)
    elif direction == "BOTTOM":
        # Teleport na horní okraj
        mouse.position = (current_pos[0], 10)

    print(f"Kurzor teleportován na novou pozici: {mouse.position}")

if __name__ == "__main__":
    # Před spuštěním nainstalujte: pip install pynput
    try:
        start_receiver()
    except KeyboardInterrupt:
        print("\nPřijímač ukončen.")
