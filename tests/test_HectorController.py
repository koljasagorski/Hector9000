import json
from Hector9000 import HectorController as HC


from tests.helpers import h9kTestHelper

Controller = None


def setup_module():
    global Controller
    Controller = HC.HectorController()


def teardown_module():
    # its MQTT client would throw out the one of the controller in test_DoseFlow (same id), and vice versa
    Controller.hector.client.disconnect()
    Controller.hector.client.loop_stop()


class Test_Controller:
    dbhelper = h9kTestHelper.dbHelper()

    def test_GetDrinksAsJSON(self):
        self.dbhelper.prepareDB()
        listed = json.loads(Controller.available_drinks_as_JSON())
        for drink in listed["drinks"]:
            drink.pop("color")          # checked in test_DrinkColors.py
            drink.pop("ingredients")    # checked in test_DrinkColors.py
        jsonfile = json.dumps(listed)

        assert jsonfile == '{"drinks": [{"name": "Extra Schuss Mate", "id": 1, "alcohol": false}, {"name": "Kiew Mule", "id": 2, "alcohol": true}, {"name": "Gin & Tonic", "id": 3, "alcohol": true}, {"name": "Screwdriver", "id": 4, "alcohol": true}, {"name": "Virgin Sunrise", "id": 5, "alcohol": false}, {"name": "Tequila Sunrise", "id": 6, "alcohol": true}, {"name": "Tschunk", "id": 7, "alcohol": true}, {"name": "Caipirinha", "id": 8, "alcohol": true}, {"name": "Gin and Sin", "id": 9, "alcohol": true}, {"name": "Horny Bull", "id": 10, "alcohol": true}, {"name": "Monkey Gland", "id": 11, "alcohol": true}, {"name": "Margarita", "id": 12, "alcohol": true}, {"name": "Shirley Temple", "id": 13, "alcohol": false}, {"name": "Raspberry Zero", "id": 14, "alcohol": false}, {"name": "Raspberry Pi", "id": 15, "alcohol": true}]}'

    def test_Get_DrinkByID(self):
        self.dbhelper.prepareDB()
        msg = message()
        msg.payload = 5

        drink = Controller._get_drink_as_JSON(msg)
        print(drink)
        assert drink == '{"id": 5, "name": "Virgin Sunrise", "ingredients": [{"name": "Orange Juice", "ammount": 225}, {"name": "Grenadine", "ammount": 25}]}'

    def __exit__(self, exc_type, exc_value, exc_traceback):
        self.dbhelper.removeDB()


class message():
    def __init__(self):
        self.payload = "0"
        self.topic = "topic"
