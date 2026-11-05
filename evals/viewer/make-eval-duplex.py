# /// script
# requires-python = "==3.13.*"
# dependencies = ["ifcopenshell==0.9.0.post1"]
# ///
from itertools import count
from pathlib import Path

import ifcopenshell
import ifcopenshell.guid

OUTPUT_PATH = Path(__file__).parent / "eval-duplex.ifc"
# ifcopenshell writes the current time into the header unless one is set
FIXED_TIMESTAMP = "2026-11-05T00:00:00"
STOREY_HEIGHT_MILLIMETRES = 3000.0
WALL_THICKNESS_MILLIMETRES = 200.0
DOOR_WIDTH_MILLIMETRES = 900.0
DOOR_HEIGHT_MILLIMETRES = 2100.0
DOOR_THICKNESS_MILLIMETRES = 50.0

STOREYS = [
    {
        "name": "Level 1",
        "elevation": 0.0,
        "doors": [("1EvalDoorL1Fire0000001", "EI30"), ("1EvalDoorL1Open0000001", None)],
        "walls": [
            {"origin": (0.0, 0.0), "along_x": True, "geometry_length": 5000.0, "quantity_length": 5000.0},
            {"origin": (0.0, 4000.0), "along_x": True, "geometry_length": 5000.0, "quantity_length": 5000.0},
            {"origin": (0.0, 0.0), "along_x": False, "geometry_length": 4000.0, "quantity_length": 4000.0},
            {"origin": (5000.0, 0.0), "along_x": False, "geometry_length": 4000.0, "quantity_length": 4000.0},
        ],
    },
    {
        "name": "Level 2",
        "elevation": STOREY_HEIGHT_MILLIMETRES,
        "doors": [("1EvalDoorL2Open0000001", None)],
        "walls": [
            {"origin": (0.0, 0.0), "along_x": True, "geometry_length": 6000.0, "quantity_length": 6000.0},
            {"origin": (0.0, 4000.0), "along_x": True, "geometry_length": 6000.0, "quantity_length": 6000.0},
        ],
    },
    {
        "name": "Level 3",
        "elevation": 2 * STOREY_HEIGHT_MILLIMETRES,
        "doors": [
            ("1EvalDoorL3Fire0000001", "EI60"),
            ("1EvalDoorL3Fire0000002", "EI30"),
            ("1EvalDoorL3Open0000001", None),
        ],
        "walls": [
            {"origin": (0.0, 0.0), "along_x": True, "geometry_length": 3000.0, "quantity_length": 3000.0},
            {"origin": (0.0, 3000.0), "along_x": True, "geometry_length": 3000.0, "quantity_length": 3000.0},
            {"origin": (0.0, 0.0), "along_x": False, "geometry_length": 3000.0, "quantity_length": 3000.0},
            {"origin": (3000.0, 0.0), "along_x": False, "geometry_length": 3000.0, "quantity_length": None},
        ],
    },
]


def fixed_global_id(prefix: str, number: int) -> str:
    global_id = f"{prefix}{number:0{22 - len(prefix)}d}"
    # ifcopenshell.guid.expand raises on text outside the IFC base64 alphabet
    ifcopenshell.guid.expand(global_id)
    return global_id


def build_model() -> ifcopenshell.file:
    model = ifcopenshell.file(schema="IFC4")
    relation_numbers = count(1)
    property_set_numbers = count(1)

    def next_relation_id() -> str:
        return fixed_global_id("1EvalRel", next(relation_numbers))

    origin = model.create_entity("IfcCartesianPoint", Coordinates=(0.0, 0.0, 0.0))
    z_axis = model.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0))
    x_axis = model.create_entity("IfcDirection", DirectionRatios=(1.0, 0.0, 0.0))
    y_axis = model.create_entity("IfcDirection", DirectionRatios=(0.0, 1.0, 0.0))
    world_placement = model.create_entity("IfcAxis2Placement3D", Location=origin, Axis=z_axis, RefDirection=x_axis)
    context = model.create_entity(
        "IfcGeometricRepresentationContext",
        ContextType="Model",
        CoordinateSpaceDimension=3,
        Precision=0.01,
        WorldCoordinateSystem=world_placement,
    )
    body_context = model.create_entity(
        "IfcGeometricRepresentationSubContext",
        ContextIdentifier="Body",
        ContextType="Model",
        ParentContext=context,
        TargetView="MODEL_VIEW",
    )
    units = model.create_entity(
        "IfcUnitAssignment",
        Units=(
            model.create_entity("IfcSIUnit", UnitType="LENGTHUNIT", Prefix="MILLI", Name="METRE"),
            model.create_entity("IfcSIUnit", UnitType="AREAUNIT", Name="SQUARE_METRE"),
            model.create_entity("IfcSIUnit", UnitType="VOLUMEUNIT", Name="CUBIC_METRE"),
            model.create_entity("IfcSIUnit", UnitType="PLANEANGLEUNIT", Name="RADIAN"),
        ),
    )
    project = model.create_entity(
        "IfcProject",
        GlobalId=fixed_global_id("1EvalProject", 1),
        Name="eval-duplex",
        RepresentationContexts=(context,),
        UnitsInContext=units,
    )

    def placed_under(parent_placement, x: float, y: float, z: float, along_x: bool = True):
        location = model.create_entity("IfcCartesianPoint", Coordinates=(x, y, z))
        relative = model.create_entity(
            "IfcAxis2Placement3D",
            Location=location,
            Axis=z_axis,
            RefDirection=x_axis if along_x else y_axis,
        )
        return model.create_entity("IfcLocalPlacement", PlacementRelTo=parent_placement, RelativePlacement=relative)

    def box_shape(length: float, thickness: float, height: float):
        profile_centre = model.create_entity("IfcCartesianPoint", Coordinates=(length / 2, 0.0))
        profile = model.create_entity(
            "IfcRectangleProfileDef",
            ProfileType="AREA",
            Position=model.create_entity("IfcAxis2Placement2D", Location=profile_centre),
            XDim=length,
            YDim=thickness,
        )
        solid = model.create_entity(
            "IfcExtrudedAreaSolid",
            SweptArea=profile,
            Position=world_placement,
            ExtrudedDirection=z_axis,
            Depth=height,
        )
        representation = model.create_entity(
            "IfcShapeRepresentation",
            ContextOfItems=body_context,
            RepresentationIdentifier="Body",
            RepresentationType="SweptSolid",
            Items=(solid,),
        )
        return model.create_entity("IfcProductDefinitionShape", Representations=(representation,))

    site_placement = placed_under(None, 0.0, 0.0, 0.0)
    site = model.create_entity(
        "IfcSite",
        GlobalId=fixed_global_id("1EvalSite", 1),
        Name="Eval site",
        ObjectPlacement=site_placement,
        CompositionType="ELEMENT",
        RefLatitude=(46, 45, 0, 0),
        RefLongitude=(7, 15, 0, 0),
        RefElevation=0.0,
    )
    building_placement = placed_under(site_placement, 0.0, 0.0, 0.0)
    building = model.create_entity(
        "IfcBuilding",
        GlobalId=fixed_global_id("1EvalBuilding", 1),
        Name="Eval duplex",
        ObjectPlacement=building_placement,
        CompositionType="ELEMENT",
    )

    material = model.create_entity("IfcMaterial", Name="Eval masonry")
    layer = model.create_entity("IfcMaterialLayer", Material=material, LayerThickness=WALL_THICKNESS_MILLIMETRES)
    layer_set = model.create_entity("IfcMaterialLayerSet", MaterialLayers=(layer,), LayerSetName="Eval wall")

    storey_entities = []
    all_walls = []
    for storey_definition in STOREYS:
        storey_placement = placed_under(building_placement, 0.0, 0.0, storey_definition["elevation"])
        storey = model.create_entity(
            "IfcBuildingStorey",
            GlobalId=fixed_global_id("1EvalStorey", len(storey_entities) + 1),
            Name=storey_definition["name"],
            ObjectPlacement=storey_placement,
            CompositionType="ELEMENT",
            Elevation=storey_definition["elevation"],
        )
        storey_entities.append(storey)
        contained = []

        for wall_index, wall_definition in enumerate(storey_definition["walls"]):
            # the first wall of each storey is the one a filter on IfcWall alone misses
            wall_class = "IfcWallStandardCase" if wall_index == 0 else "IfcWall"
            wall = model.create_entity(
                wall_class,
                GlobalId=fixed_global_id("1EvalWall", len(all_walls) + 1),
                Name=f"{storey_definition['name']} wall {wall_index + 1}",
                ObjectPlacement=placed_under(storey_placement, *wall_definition["origin"], 0.0, wall_definition["along_x"]),
                Representation=box_shape(
                    wall_definition["geometry_length"], WALL_THICKNESS_MILLIMETRES, STOREY_HEIGHT_MILLIMETRES
                ),
                PredefinedType="STANDARD",
            )
            contained.append(wall)
            all_walls.append(wall)
            if wall_definition["quantity_length"] is not None:
                quantity = model.create_entity(
                    "IfcElementQuantity",
                    GlobalId=fixed_global_id("1EvalQto", len(all_walls)),
                    Name="Qto_WallBaseQuantities",
                    Quantities=(
                        model.create_entity(
                            "IfcQuantityLength",
                            Name="Length",
                            LengthValue=wall_definition["quantity_length"],
                        ),
                    ),
                )
                model.create_entity(
                    "IfcRelDefinesByProperties",
                    GlobalId=next_relation_id(),
                    RelatedObjects=(wall,),
                    RelatingPropertyDefinition=quantity,
                )

        for door_index, (door_global_id, fire_rating) in enumerate(storey_definition["doors"]):
            door = model.create_entity(
                "IfcDoor",
                GlobalId=door_global_id,
                Name=f"{storey_definition['name']} door {door_index + 1}",
                ObjectPlacement=placed_under(storey_placement, 500.0 + 1100.0 * door_index, -300.0, 0.0),
                Representation=box_shape(DOOR_WIDTH_MILLIMETRES, DOOR_THICKNESS_MILLIMETRES, DOOR_HEIGHT_MILLIMETRES),
                OverallHeight=DOOR_HEIGHT_MILLIMETRES,
                OverallWidth=DOOR_WIDTH_MILLIMETRES,
            )
            contained.append(door)
            common_properties = [
                model.create_entity(
                    "IfcPropertySingleValue",
                    Name="IsExternal",
                    NominalValue=model.create_entity("IfcBoolean", False),
                )
            ]
            if fire_rating is not None:
                common_properties.append(
                    model.create_entity(
                        "IfcPropertySingleValue",
                        Name="FireRating",
                        NominalValue=model.create_entity("IfcLabel", fire_rating),
                    )
                )
            property_set = model.create_entity(
                "IfcPropertySet",
                GlobalId=fixed_global_id("1EvalPset", next(property_set_numbers)),
                Name="Pset_DoorCommon",
                HasProperties=tuple(common_properties),
            )
            model.create_entity(
                "IfcRelDefinesByProperties",
                GlobalId=next_relation_id(),
                RelatedObjects=(door,),
                RelatingPropertyDefinition=property_set,
            )

        model.create_entity(
            "IfcRelContainedInSpatialStructure",
            GlobalId=next_relation_id(),
            RelatedElements=tuple(contained),
            RelatingStructure=storey,
        )

    model.create_entity(
        "IfcRelAssociatesMaterial",
        GlobalId=next_relation_id(),
        RelatedObjects=tuple(all_walls),
        RelatingMaterial=model.create_entity(
            "IfcMaterialLayerSetUsage",
            ForLayerSet=layer_set,
            LayerSetDirection="AXIS2",
            DirectionSense="POSITIVE",
            OffsetFromReferenceLine=-WALL_THICKNESS_MILLIMETRES / 2,
        ),
    )
    model.create_entity(
        "IfcRelAggregates",
        GlobalId=next_relation_id(),
        RelatingObject=project,
        RelatedObjects=(site,),
    )
    model.create_entity(
        "IfcRelAggregates",
        GlobalId=next_relation_id(),
        RelatingObject=site,
        RelatedObjects=(building,),
    )
    model.create_entity(
        "IfcRelAggregates",
        GlobalId=next_relation_id(),
        RelatingObject=building,
        RelatedObjects=tuple(storey_entities),
    )

    model.header.file_name.name = "eval-duplex.ifc"
    model.header.file_name.time_stamp = FIXED_TIMESTAMP
    model.header.file_name.preprocessor_version = "make-eval-duplex.py"
    model.header.file_name.originating_system = "make-eval-duplex.py"
    return model


build_model().write(str(OUTPUT_PATH))
print(OUTPUT_PATH)
